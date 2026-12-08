import asyncio
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from loguru import logger
from pydantic import SecretStr

import consortium.client.client as client_module
import consortium.client.client_session as session_module
import consortium.client.commands.core_commands.client_session as command_module
import consortium.client.repl_interface.base_interpreter as interpreter_module
import consortium.client.utils.client_session_command_utils as helper_module
from consortium.client.client import Client
from consortium.client.client_session import ClientSession
from consortium.client.client_sessions_service import ClientSessionsService
from consortium.client.commands.core_commands.client_session import (
    ConnectedSessionCommand,
    DisconnectedSessionCommand,
)
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.exceptions.rest_api_exceptions import (
    RestAPIConnectionError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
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

pytestmark = pytest.mark.anyio


def _session(logout_error=None):
    session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    rest = session.rest_api
    rest.logged_in = True
    rest.json_web_token = "token"
    rest.logout = AsyncMock(side_effect=logout_error)
    http_session = SimpleNamespace(
        headers={"Authorization": "Bearer token"}, close=AsyncMock()
    )
    rest._session = http_session
    websocket = session.websockets_api
    websocket.connected = True
    websocket._websocket = SimpleNamespace(close=AsyncMock())
    session.name = "session"
    session.connected = True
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
    session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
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


@pytest.mark.parametrize("show_password", [False, True])
@pytest.mark.parametrize(
    ("released", "expected"),
    [
        (None, "v0.1.0a1 (Test) (release date unknown)"),
        ("2026-11-25T00:00:00+00:00", "v0.1.0a1 (Test) released 2026-11-25 00:00:00"),
    ],
)
async def test_session_info_handles_unknown_and_known_release_dates(
    monkeypatch, capsys, show_password, released, expected
):
    from datetime import UTC, datetime

    from rich.console import Console

    from consortium.client.utils import client_session_command_utils as session_utils

    session = SimpleNamespace(
        client_session_id=uuid.uuid4(),
        name="Local session",
        description="",
        username="user",
        password=SecretStr("secret"),
        remote_host="localhost",
        remote_port=9999,
        connected=True,
        datetime_connected=datetime(2026, 11, 25, tzinfo=UTC),
        rest_api=SimpleNamespace(
            get_own_user_info=AsyncMock(return_value={"role": {"name": "ADMIN"}}),
            get_server_release=AsyncMock(
                return_value={
                    "version": "0.1.0a1",
                    "codename": "Test",
                    "datetime_released": released,
                }
            ),
        ),
    )
    monkeypatch.setattr(
        session_utils,
        "client_sessions_service",
        SimpleNamespace(
            get_client_session_by_client_session_id=Mock(return_value=session)
        ),
    )
    monkeypatch.setattr(session_utils, "console", Console(width=160))

    await session_utils.display_client_session_info(
        client_session_id=session.client_session_id,
        show_password=show_password,
    )

    output = capsys.readouterr().out
    assert expected in output
    assert ("secret" in output) is show_password


@pytest.mark.parametrize(
    ("error", "expected_detail"),
    [
        (
            RestAPIOperationError(401, "UNAUTHORIZED", "Revoked", {"field": "token"}),
            {"field": "token"},
        ),
        (RestAPIConnectionError("GET", "http://localhost:9999/api/users/me"), None),
        (
            RestAPIProtocolError(
                "GET", "http://localhost:9999/api/users/me", 200, "Invalid JSON"
            ),
            None,
        ),
    ],
)
async def test_session_info_reports_rest_errors_without_propagating(
    monkeypatch, error, expected_detail
):
    from consortium.client.utils import client_session_command_utils as session_utils

    session = SimpleNamespace(
        client_session_id=uuid.uuid4(),
        rest_api=SimpleNamespace(
            get_own_user_info=AsyncMock(side_effect=error),
            get_server_release=AsyncMock(),
        ),
    )
    monkeypatch.setattr(
        session_utils,
        "client_sessions_service",
        SimpleNamespace(
            get_client_session_by_client_session_id=Mock(return_value=session)
        ),
    )
    print_error = Mock()
    print_error_detail = Mock()
    monkeypatch.setattr(session_utils, "print_error", print_error)
    monkeypatch.setattr(session_utils, "print_error_detail", print_error_detail)

    await session_utils.display_client_session_info(session.client_session_id, False)

    assert print_error.call_args.kwargs["exc"] is error
    if expected_detail is not None:
        print_error_detail.assert_called_once_with(expected_detail)
    else:
        print_error_detail.assert_not_called()
