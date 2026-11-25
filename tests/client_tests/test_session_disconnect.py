import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import consortium.client.commands.core_commands.exit as exit_module
import consortium.client.commands.home_interpreter_commands.client_session as command_module
import consortium.client.repl_interface.base_interpreter as interpreter_module
import consortium.client.utils.client_session_command_utils as helper_module
from consortium.client.client_rest_api import RestAPI
from consortium.client.client_session import ClientSession
from consortium.client.client_sessions_service import ClientSessionsService
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.commands.disconnected_interpreter_commands.client_session import (
    SessionCommand as DisconnectedSessionCommand,
)
from consortium.client.commands.home_interpreter_commands.client_session import (
    SessionCommand,
)
from consortium.client.exceptions.rest_api_exceptions import RestAPIOperationError
from consortium.client.models.context_models import (
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    ExitClientSignal,
)
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


def _session(logout_error=None):
    rest = object.__new__(RestAPI)
    rest.logged_in = True
    rest.json_web_token = "token"
    rest.logout = AsyncMock(side_effect=logout_error)
    http_session = SimpleNamespace(
        headers={"Authorization": "Bearer token"}, close=AsyncMock()
    )
    rest._session = http_session
    websocket = WebsocketsEventsAPI("localhost", 9999)
    websocket.connected = True
    websocket._websocket = SimpleNamespace(close=AsyncMock())
    session = object.__new__(ClientSession)
    session.client_session_id = uuid.uuid4()
    session.name = "session"
    session.remote_host = "localhost"
    session.remote_port = 9999
    session.connected = True
    session.rest_api = rest
    session.websockets_api = websocket
    session.completion_store = None
    session._http_session = http_session
    return session


@pytest.fixture
def service(monkeypatch):
    service = ClientSessionsService()
    monkeypatch.setattr(helper_module, "client_sessions_service", service)
    monkeypatch.setattr(command_module, "client_sessions_service", service)
    monkeypatch.setattr(exit_module, "client_sessions_service", service)
    monkeypatch.setattr(interpreter_module, "_client_sessions_service", service)
    monkeypatch.setattr(helper_module, "print_error", Mock())
    monkeypatch.setattr(helper_module, "print_success", Mock())
    return service


@pytest.mark.parametrize("context_type", ["current", "other", "disconnected"])
@pytest.mark.parametrize("logout_fails", [False, True])
async def test_disconnect_reports_logout_failure_and_selects_the_correct_signal(
    service, context_type, logout_fails
):
    error = (
        RestAPIOperationError(503, "UNAVAILABLE", "Logout unavailable", None)
        if logout_fails
        else None
    )
    target = _session(error)
    service._client_sessions[str(target.client_session_id)] = target
    command = (
        DisconnectedSessionCommand()
        if context_type == "disconnected"
        else SessionCommand()
    )
    arguments = ["disconnect"]
    if context_type != "current":
        arguments.append(str(target.client_session_id))
    context_args = {
        "command": "session",
        "arguments": arguments,
        "raw_input": "session " + " ".join(arguments),
        "parsed_args": command.parse_arguments(arguments),
        "interpreter_context": BaseInterpreterContext(),
    }
    if context_type == "disconnected":
        context = DisconnectedContext(**context_args)
    else:
        current = target if context_type == "current" else _session()
        service._client_sessions[str(current.client_session_id)] = current
        context = ConnectedContext(client_session=current, **context_args)

    signal = await command.run(context)

    assert isinstance(
        signal, ExitClientSessionSignal if context_type == "current" else ContinueSignal
    )
    assert str(target.client_session_id) not in service._client_sessions
    assert not target.connected
    assert not target.websockets_api.connected
    assert not target.rest_api.logged_in
    assert target.rest_api.json_web_token is None
    assert target.rest_api._session is None
    assert target._http_session.headers == {}
    target._http_session.close.assert_awaited_once()
    if context_type == "other":
        assert service.get_all_client_sessions() == [current]
        assert current.connected
        current.rest_api.logout.assert_not_awaited()
        current._http_session.close.assert_not_awaited()
    if logout_fails:
        assert helper_module.print_error.call_args.kwargs["exc"] is error
        helper_module.print_success.assert_not_called()
    else:
        helper_module.print_error.assert_not_called()
        helper_module.print_success.assert_called_once()


async def test_current_session_logout_failure_exits_the_interpreter_without_another_prompt(
    service,
):
    error = RestAPIOperationError(503, "UNAVAILABLE", "Logout unavailable", None)
    session = _session(error)
    service._client_sessions[str(session.client_session_id)] = session
    command = SessionCommand()
    interpreter = BaseConnectedInterpreter(
        prompt="> ",
        commands=[command],
        client_session=session,
        interpreter_context=BaseInterpreterContext(),
    )
    interpreter.prompt_reader.read_complete_input = AsyncMock(
        return_value="session disconnect"
    )
    interpreter._enter = AsyncMock()
    interpreter._exit = AsyncMock()
    interpreter._loop = AsyncMock()

    signal = await asyncio.wait_for(interpreter.run(), 1)

    assert isinstance(signal, ExitClientSessionSignal)
    interpreter.prompt_reader.read_complete_input.assert_awaited_once()
    interpreter._exit.assert_awaited_once()
    assert service.get_all_client_sessions() == []
    assert helper_module.print_error.call_args.kwargs["exc"] is error


async def test_exit_continues_other_session_cleanup_after_logout_failure(service):
    failing = _session(
        RestAPIOperationError(503, "UNAVAILABLE", "Logout unavailable", None)
    )
    healthy = _session()
    for session in (failing, healthy):
        service._client_sessions[str(session.client_session_id)] = session
    command = ExitCommand()
    context = ConnectedContext(
        command="exit",
        arguments=[],
        raw_input="exit",
        parsed_args=command.parse_arguments([]),
        client_session=failing,
        interpreter_context=BaseInterpreterContext(),
    )

    signal = await command.run(context)

    assert isinstance(signal, ExitClientSignal)
    for session in (failing, healthy):
        assert not session.connected
        assert not session.websockets_api.connected
        assert not session.rest_api.logged_in
        assert session.rest_api._session is None
        session._http_session.close.assert_awaited_once()
