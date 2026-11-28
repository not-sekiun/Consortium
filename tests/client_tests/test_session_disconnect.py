import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger

import consortium.client.client as client_module
import consortium.client.client_session as session_module
import consortium.client.commands.core_commands.client_session as command_module
import consortium.client.repl_interface.base_interpreter as interpreter_module
import consortium.client.utils.client_session_command_utils as helper_module
from consortium.client.client import Client
from consortium.client.client_rest_api import RestAPI
from consortium.client.client_session import ClientSession
from consortium.client.client_sessions_service import ClientSessionsService
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.commands.core_commands.client_session import (
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.exceptions.rest_api_exceptions import RestAPIOperationError
from consortium.client.models.context_models import (
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    ExitClientSignal,
)
from consortium.client.models.logging_models import LoggerType
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter
from consortium.client.repl_interface.completion_store import CompletionStore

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
    session.completion_store = CompletionStore(rest, websocket)
    session._http_session = http_session
    return session


@pytest.fixture
def service(monkeypatch):
    service = ClientSessionsService()
    monkeypatch.setattr(helper_module, "client_sessions_service", service)
    monkeypatch.setattr(command_module, "client_sessions_service", service)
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
        else ConnectedSessionCommand()
    )
    arguments = ["disconnect"]
    if context_type != "current":
        arguments.append(str(target.client_session_id))
    context_args = {
        "command": "session",
        "arguments": arguments,
        "raw_input": "session " + " ".join(arguments),
        "parsed_args": command.parse_arguments(arguments),
        "repl_state": ReplState(),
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
    command = ConnectedSessionCommand()
    interpreter = BaseConnectedInterpreter(
        prompt="> ",
        commands=[command],
        client_session=session,
        repl_state=ReplState(),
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


async def test_exit_command_only_emits_exit_signal(service):
    session = _session()
    service._client_sessions[str(session.client_session_id)] = session
    command = ExitCommand()
    context = ConnectedContext(
        command="exit",
        arguments=[],
        raw_input="exit",
        parsed_args=command.parse_arguments([]),
        client_session=session,
        repl_state=ReplState(),
    )

    signal = await command.run(context)

    assert isinstance(signal, ExitClientSignal)
    assert session.connected
    assert str(session.client_session_id) in service._client_sessions
    session.rest_api.logout.assert_not_awaited()
    session._http_session.close.assert_not_awaited()


async def test_client_disconnect_all_sessions_continues_after_logout_failure(
    service, monkeypatch
):
    failing = _session(
        RestAPIOperationError(503, "UNAVAILABLE", "Logout unavailable", None)
    )
    healthy = _session()
    for session in (failing, healthy):
        service._client_sessions[str(session.client_session_id)] = session
    client = object.__new__(Client)
    client._client_sessions_service = service
    monkeypatch.setattr(client_module, "print_info", Mock())
    monkeypatch.setattr(client_module, "print_success", Mock())
    monkeypatch.setattr(client_module, "print_error", Mock())

    await client._disconnect_all_sessions()

    assert service.get_all_client_sessions() == []
    for session in (failing, healthy):
        assert not session.connected
        assert not session.websockets_api.connected
        assert not session.rest_api.logged_in
        assert session.rest_api._session is None
        session._http_session.close.assert_awaited_once()
    client_module.print_error.assert_called_once()
    client_module.print_success.assert_called_once()


@pytest.mark.parametrize("method_name", ["close", "disconnect"])
async def test_teardown_runs_all_steps_and_preserves_earlier_failures_in_notes(
    method_name,
):
    session = _session()
    stop_error = RuntimeError("stop failed")
    ws_error = OSError("socket close failed")
    rest_error = RestAPIOperationError(503, "UNAVAILABLE", "rest failed", None)
    session.completion_store.stop = AsyncMock(side_effect=stop_error)
    session.websockets_api.close = AsyncMock(side_effect=ws_error)
    rest_cleanup = AsyncMock(side_effect=rest_error)
    setattr(session.rest_api, method_name, rest_cleanup)

    with pytest.raises(RestAPIOperationError) as raised:
        await getattr(session, method_name)()

    assert raised.value is rest_error
    assert not session.connected
    session.completion_store.stop.assert_awaited_once_with()
    session.websockets_api.close.assert_awaited_once()
    rest_cleanup.assert_awaited_once()
    assert raised.value.__notes__ == [
        f"Earlier session teardown step also failed: {stop_error}",
        f"Earlier session teardown step also failed: {ws_error}",
    ]


async def test_teardown_runs_remaining_steps_on_cancellation():
    session = _session()
    stop_error = RuntimeError("stop failed")
    cancelled = asyncio.CancelledError("cancelled")
    session.completion_store.stop = AsyncMock(side_effect=stop_error)
    session.websockets_api.close = AsyncMock(side_effect=cancelled)
    session.rest_api.close = AsyncMock()

    with pytest.raises(asyncio.CancelledError) as raised:
        await session.close()

    assert raised.value is cancelled
    assert not session.connected
    session.completion_store.stop.assert_awaited_once_with()
    session.websockets_api.close.assert_awaited_once()
    session.rest_api.close.assert_awaited_once()
    assert raised.value.__notes__ == [
        f"Earlier session teardown step also failed: {stop_error}",
    ]


def test_completion_error_logs_and_prints(monkeypatch):
    session = ClientSession("user", "password", "localhost", 9999)
    print_error_mock = Mock()
    monkeypatch.setattr(session_module, "print_error", print_error_mock)
    records = []
    sink_id = logger.add(lambda msg: records.append(msg.record), level="WARNING")
    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    try:
        session._completion_data_error("assets", error)
        assert len(records) == 1
        assert records[0]["extra"]["logger_type"] == LoggerType.CLIENT_SESSION_LOGGER
        assert records[0]["extra"]["logger_name"] == str(session)
        assert "Failed to refresh assets completion data." in records[0]["message"]
        print_error_mock.assert_called_once_with(
            "Failed to refresh assets completion data.",
            exc=error,
        )
    finally:
        logger.remove(sink_id)
