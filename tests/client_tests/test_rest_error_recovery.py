from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

import consortium.client.client as client_module
import consortium.client.repl_interface.base_interpreter as interpreter_module
from consortium.client.client import Client
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.exceptions.rest_api_exceptions import (
    RestAPIConnectionError,
    RestAPIOperationError,
    RestAPIProtocolError,
)
from consortium.client.models.interpreter_context_models import BaseInterpreterContext
from consortium.client.models.interpreter_signal_models import (
    ExitClientSessionSignal,
    ExitClientSignal,
    SwitchHomeInterpreterSignal,
)
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
    BaseDisconnectedInterpreter,
)

pytestmark = pytest.mark.anyio
URL = "http://localhost:9999/api/assets/all"


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def interpreter(monkeypatch):
    session = SimpleNamespace(
        client_session_id="session",
        remote_host="localhost",
        remote_port=9999,
        username="operator",
        websockets_api=WebsocketsEventsAPI("localhost", 9999),
        completion_store=None,
    )
    interpreter = BaseConnectedInterpreter(
        prompt="> ",
        commands=[],
        client_session=session,
        interpreter_context=BaseInterpreterContext(),
    )
    interpreter.prompt_reader.read_complete_input = AsyncMock(return_value="command")
    interpreter._enter = AsyncMock()
    interpreter._exit = AsyncMock()
    interpreter._loop = AsyncMock()
    interpreter.command_registry = SimpleNamespace(
        parse_input_string=Mock(),
        dispatch=AsyncMock(),
    )
    service = Mock()
    service.remove_client_session_by_client_session_id = AsyncMock()
    monkeypatch.setattr(interpreter_module, "_client_sessions_service", service)
    monkeypatch.setattr(interpreter_module, "print_error", Mock())
    monkeypatch.setattr(interpreter_module, "print_error_detail", Mock())
    monkeypatch.setattr(interpreter_module, "print_info", Mock())
    return interpreter, service


async def test_protocol_error_returns_to_the_prompt(interpreter):
    interpreter, service = interpreter
    signal = SwitchHomeInterpreterSignal()
    interpreter.command_registry.dispatch.side_effect = [
        RestAPIProtocolError("GET", URL, 200, "Invalid JSON"),
        signal,
    ]

    assert await interpreter.run() is signal

    assert interpreter.command_registry.dispatch.await_count == 2
    interpreter._exit.assert_awaited_once()
    service.remove_client_session_by_client_session_id.assert_not_awaited()


async def test_transport_error_uses_connection_loss_recovery(interpreter):
    interpreter, service = interpreter
    interpreter.command_registry.dispatch.side_effect = RestAPIConnectionError(
        "GET", URL
    )

    assert isinstance(await interpreter.run(), ExitClientSessionSignal)

    service.remove_client_session_by_client_session_id.assert_awaited_once_with(
        client_session_id="session"
    )


@pytest.mark.parametrize(
    "error",
    [
        RestAPIProtocolError("GET", URL, 200, "Invalid JSON"),
        RestAPIOperationError(503, "UNAVAILABLE", "Try later", None),
    ],
)
async def test_entry_errors_return_a_valid_signal(interpreter, error):
    interpreter, _ = interpreter
    interpreter._enter.side_effect = error

    assert isinstance(await interpreter.run(), ExitClientSessionSignal)

    interpreter.command_registry.dispatch.assert_not_awaited()


@pytest.mark.parametrize("phase", ["entry", "dispatch"])
async def test_revoked_session_401_removes_session_and_exits(interpreter, phase):
    interpreter, service = interpreter
    error = RestAPIOperationError(
        401, "UNAUTHORIZED", "Session revoked", {"reason": "expired"}
    )
    if phase == "entry":
        interpreter._enter.side_effect = error
    else:
        interpreter.command_registry.dispatch.side_effect = error

    assert isinstance(await interpreter.run(), ExitClientSessionSignal)

    service.remove_client_session_by_client_session_id.assert_awaited_once_with(
        client_session_id="session"
    )
    interpreter_module.print_error_detail.assert_called_once_with({"reason": "expired"})


def test_bottom_toolbars_reflect_connected_and_disconnected_modes(interpreter):
    connected, _ = interpreter
    disconnected = BaseDisconnectedInterpreter(
        prompt="> ",
        commands=[],
        interpreter_context=BaseInterpreterContext(),
    )

    assert "CONNECTED" in connected._get_bottom_toolbar().value
    assert "localhost:9999" in connected._get_bottom_toolbar().value
    assert "operator" in connected._get_bottom_toolbar().value
    assert "DISCONNECTED" in disconnected._get_bottom_toolbar().value


@pytest.mark.parametrize(
    "error",
    [
        RestAPIProtocolError("POST", URL, 200, "Invalid JSON"),
        RestAPIConnectionError("POST", URL),
        RestAPIOperationError(503, "UNAVAILABLE", "Try later", None),
    ],
)
async def test_startup_connection_handles_all_rest_errors(monkeypatch, error):
    client = object.__new__(Client)
    client._client_config = SimpleNamespace(
        username="user", password="password", remote_host="localhost", remote_port=9999
    )
    client._client_sessions_service = SimpleNamespace(
        create_client_session=AsyncMock(side_effect=error)
    )
    monkeypatch.setattr(client_module, "print_error", Mock())

    assert await Client._connect.__wrapped__(client) is None

    assert client_module.print_error.call_args.kwargs["exc"] is error


async def test_startup_banner_error_does_not_abort_the_client(monkeypatch):
    client = object.__new__(Client)
    session = Mock()
    client._client_sessions_service = SimpleNamespace(
        get_all_client_sessions=Mock(return_value=[])
    )
    client._connect = AsyncMock(return_value=session)
    client._handle_client_session = AsyncMock(return_value=ExitClientSignal())
    display_banner_mock = AsyncMock(
        side_effect=RestAPIProtocolError("GET", URL, 200, "Invalid JSON")
    )
    monkeypatch.setattr(client_module, "display_banner", display_banner_mock)
    monkeypatch.setattr(client_module, "print_error", Mock())
    monkeypatch.setattr(
        client_module, "print_containerized_working_directory_notice", Mock()
    )

    await client.run()

    display_banner_mock.assert_awaited_once_with(rest_api=session.rest_api)
    client._handle_client_session.assert_awaited_once_with(client_session=session)
    assert isinstance(
        client_module.print_error.call_args.kwargs["exc"], RestAPIProtocolError
    )


async def test_client_run_disconnects_connected_sessions_on_unexpected_error(
    monkeypatch,
):
    client = object.__new__(Client)
    failing_session = SimpleNamespace(
        client_session_id="failing", connected=True, rest_api=Mock()
    )
    healthy_session = SimpleNamespace(
        client_session_id="healthy", connected=True, rest_api=Mock()
    )
    disconnected_session = SimpleNamespace(
        client_session_id="disconnected", connected=False, rest_api=Mock()
    )
    removed = []

    async def remove_session(*, client_session_id):
        removed.append(client_session_id)
        if client_session_id == "failing":
            raise RestAPIOperationError(503, "UNAVAILABLE", "Logout failed", None)

    client._client_sessions_service = SimpleNamespace(
        get_all_client_sessions=Mock(
            return_value=[failing_session, healthy_session, disconnected_session]
        ),
        remove_client_session_by_client_session_id=AsyncMock(
            side_effect=remove_session
        ),
    )
    client._connect = AsyncMock(return_value=healthy_session)
    client._handle_client_session = AsyncMock(side_effect=TypeError("boom"))
    monkeypatch.setattr(client_module, "display_banner", AsyncMock())
    monkeypatch.setattr(client_module, "print_error", Mock())
    monkeypatch.setattr(
        client_module, "print_containerized_working_directory_notice", Mock()
    )

    with pytest.raises(TypeError, match="boom"):
        await client.run()

    assert removed == ["failing", "healthy"]
    client_module.print_error.assert_called_once()
