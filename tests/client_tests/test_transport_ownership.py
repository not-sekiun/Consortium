import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, create_autospec

import aiohttp
import pytest
from pydantic import SecretStr

import consortium.client.client_session as session_module
import consortium.client.repl_interface.base_interpreter as interpreter_module
from consortium.client.client_rest_api import RestAPI
from consortium.client.client_session import ClientSession
from consortium.client.client_sessions_service import ClientSessionsService
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI
from consortium.client.exceptions.rest_api_exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIOperationError,
)
from consortium.client.models.interpreter_signal_models import (
    ExitClientSessionSignal,
    ExitClientSignal,
    SwitchHomeInterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_interpreter import (
    BaseConnectedInterpreter,
)
from consortium.client.repl_interface.completion_store import CompletionStore
from consortium.client.utils.lifecycle_utils import complete_cleanup
from consortium.client.utils.repository_resource_command_utils import (
    download_resource_stream_to_file,
)
from tests.client_tests.test_websocket_lifecycle import connection as connection

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def rest_transport(monkeypatch):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = None
    response.__aenter__.return_value = response
    response.json = AsyncMock(
        return_value={"token_type": "bearer", "access_token": "token"}
    )
    session = Mock(closed=False)
    session.headers = {}

    async def close():
        session.closed = True

    session.close = AsyncMock(side_effect=close)
    session.request.return_value = response
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=session))
    return (
        RestAPI(
            username="user",
            password=SecretStr("password"),
            remote_host="localhost",
            remote_port=9999,
        ),
        session,
        response,
    )


@pytest.mark.parametrize(
    ("status", "body", "error_type"),
    [
        (401, None, InvalidRestAPICredentialsError),
        (503, {"error": "unavailable"}, RestAPIOperationError),
        (200, {}, InvalidServerRestAPILoginResponseError),
    ],
)
async def test_failed_login_closes_all_local_http_state(
    rest_transport, status, body, error_type
):
    api, session, response = rest_transport
    response.status = status
    response.json.return_value = body
    with pytest.raises(error_type):
        await api.connect()
    assert session.closed
    assert not api.logged_in
    assert api.json_web_token is None
    assert "Authorization" not in session.headers
    response.__aexit__.assert_awaited_once()


async def test_cancelled_login_closes_http_without_wrapping_cancellation(
    rest_transport,
):
    api, session, response = rest_transport
    cancelled = asyncio.CancelledError()
    response.json.side_effect = cancelled
    with pytest.raises(asyncio.CancelledError) as raised:
        await api.connect()
    assert raised.value is cancelled
    assert session.closed
    response.__aexit__.assert_awaited_once()


async def test_logout_failure_closes_locally_and_disconnect_is_idempotent(
    rest_transport,
):
    api, session, response = rest_transport
    await api.connect()
    response.status = 503
    response.json.return_value = {"error": "unavailable"}
    with pytest.raises(RestAPIOperationError):
        await api.disconnect()
    assert session.closed
    assert not api.logged_in
    assert api.json_web_token is None
    assert session.headers == {}
    count = session.request.call_count
    await api.disconnect()
    assert session.request.call_count == count


async def test_closed_rest_transport_can_reconnect(rest_transport, monkeypatch):
    api, session, response = rest_transport
    await api.connect()
    await api.close()
    replacement = Mock(closed=False)
    replacement.headers = {}
    replacement.request.return_value = response
    monkeypatch.setattr(aiohttp, "ClientSession", Mock(return_value=replacement))
    await api.connect()
    assert api.logged_in
    assert api._session is replacement
    assert replacement.headers == {"Authorization": "Bearer token"}
    assert session.closed


@pytest.mark.parametrize("failure_phase", ["rest", "websocket", "completion_store"])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_partial_session_connection_rolls_back_both_transports(
    monkeypatch, failure_phase, error_type
):
    rest = SimpleNamespace(
        connect=AsyncMock(), close=AsyncMock(), json_web_token="token"
    )
    websocket = SimpleNamespace(
        connect=AsyncMock(),
        close=AsyncMock(),
        subscribe_to_events=AsyncMock(),
        unsubscribe_from_events=AsyncMock(),
        connected=False,
    )
    cause = error_type("failed")
    if failure_phase == "rest":
        rest.connect.side_effect = cause
    elif failure_phase == "websocket":
        websocket.connect.side_effect = cause
    else:
        websocket.subscribe_to_events.side_effect = cause
    monkeypatch.setattr(session_module, "RestAPI", Mock(return_value=rest))
    monkeypatch.setattr(
        session_module, "WebsocketsEventsAPI", Mock(return_value=websocket)
    )
    session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    with pytest.raises(error_type) as raised:
        await session.connect()
    assert raised.value is cause
    rest.close.assert_awaited_once()
    websocket.close.assert_awaited_once()
    assert not session.connected


async def test_session_connect_starts_completion_store_and_disconnect_stops_it(
    monkeypatch,
):
    rest = SimpleNamespace(
        connect=AsyncMock(),
        close=AsyncMock(),
        disconnect=AsyncMock(),
        json_web_token="token",
        **{
            method: AsyncMock(
                return_value=[{"resource_id": "asset-1"}]
                if method == "get_all_assets"
                else []
            )
            for method in (
                "get_all_assets",
                "get_all_artifacts",
                "get_all_payloads",
                "get_all_agents",
                "get_all_agent_tasks",
                "get_all_listeners",
                "get_all_listener_templates",
                "get_all_agent_generators",
                "get_all_agent_templates",
            )
        },
    )
    websocket = SimpleNamespace(
        connect=AsyncMock(),
        close=AsyncMock(),
        subscribe_to_events=AsyncMock(),
        unsubscribe_from_events=AsyncMock(),
        connected=True,
    )
    monkeypatch.setattr(session_module, "RestAPI", Mock(return_value=rest))
    monkeypatch.setattr(
        session_module, "WebsocketsEventsAPI", Mock(return_value=websocket)
    )
    session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )

    await session.connect()
    assert session.connected
    websocket.subscribe_to_events.assert_awaited_once()
    assert await session.completion_store.get(Autocomplete.ASSET_ID) == ["asset-1"]
    rest.get_all_assets.assert_awaited_once()

    await session.disconnect()
    assert not session.connected
    websocket.unsubscribe_from_events.assert_not_awaited()
    websocket.close.assert_awaited_once()
    rest.disconnect.assert_awaited_once()
    # After disconnect stops the store, events/gets no longer trigger fetches.
    rest.get_all_agents.return_value = [{"agent_id": "agent-1"}]
    assert await session.completion_store.get(Autocomplete.AGENT_ID) == []
    rest.get_all_agents.assert_not_awaited()


async def test_session_disconnect_attempts_both_transports_and_registry_removes_failed_logout():
    session = ClientSession(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    session.connected = True
    error = RestAPIOperationError(503, "UNAVAILABLE", "Unavailable", None)
    session.completion_store = SimpleNamespace(stop=AsyncMock())
    session.websockets_api = SimpleNamespace(
        close=AsyncMock(side_effect=OSError("socket close failed"))
    )
    session.rest_api = SimpleNamespace(disconnect=AsyncMock(side_effect=error))
    service = ClientSessionsService()
    session_id = str(session.client_session_id)
    service._client_sessions[session_id] = session
    with pytest.raises(RestAPIOperationError) as raised:
        await service.remove_client_session_by_client_session_id(
            client_session_id=session_id
        )
    assert raised.value is error
    assert service.get_all_client_sessions() == []
    assert not session.connected
    session.completion_store.stop.assert_awaited_once_with()
    session.rest_api.disconnect.assert_awaited_once()


@pytest.mark.parametrize("kind", ["asset", "artifact", "payload"])
async def test_closing_public_download_closes_its_response(rest_transport, kind):
    api, session, response = rest_transport
    api.logged_in = True
    api._session = session

    async def chunks(_size):
        yield b"first"
        await asyncio.Event().wait()

    response.content.iter_chunked = chunks
    stream = getattr(api, f"download_{kind}_by_resource_id")("resource")
    assert await anext(stream) == b"first"
    await stream.aclose()
    response.__aexit__.assert_awaited_once()


async def test_file_writer_failure_closes_public_stream_and_preserves_destination(
    rest_transport, tmp_path, monkeypatch
):
    api, session, response = rest_transport
    api.logged_in = True
    api._session = session

    async def chunks(_size):
        yield b"first"
        yield b"second"

    response.content.iter_chunked = chunks
    output = tmp_path / "resource"
    output.write_bytes(b"original")
    original_open = type(output).open

    class FailingFile:
        def __init__(self, file):
            self.file = file

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return self.file.__exit__(*args)

        def write(self, _chunk):
            raise OSError("write failed")

    def open_file(path, *args, **kwargs):
        file = original_open(path, *args, **kwargs)
        return FailingFile(file) if path.suffix == ".partial" else file

    monkeypatch.setattr(type(output), "open", open_file)
    with pytest.raises(OSError, match="write failed"):
        await download_resource_stream_to_file(
            api.download_asset_by_resource_id("resource"), output
        )
    assert output.read_bytes() == b"original"
    assert list(tmp_path.glob("*.partial")) == []
    response.__aexit__.assert_awaited_once()


async def test_cancelling_file_download_closes_public_stream_and_removes_partial(
    rest_transport, tmp_path
):
    api, session, response = rest_transport
    api.logged_in = True
    api._session = session
    waiting = asyncio.Event()

    async def chunks(_size):
        yield b"first"
        waiting.set()
        await asyncio.Event().wait()

    response.content.iter_chunked = chunks
    output = tmp_path / "resource"
    operation = asyncio.create_task(
        download_resource_stream_to_file(
            api.download_asset_by_resource_id("resource"), output
        )
    )
    await waiting.wait()
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert not output.exists()
    assert list(tmp_path.glob("*.partial")) == []
    response.__aexit__.assert_awaited_once()


@pytest.mark.parametrize("cleanup_fails", [False, True])
async def test_cleanup_finishes_despite_repeated_cancellation(cleanup_fails):
    entered = asyncio.Event()
    release = asyncio.Event()
    finished = asyncio.Event()

    async def cleanup():
        entered.set()
        await release.wait()
        finished.set()
        if cleanup_fails:
            raise OSError("cleanup failed")

    operation = asyncio.create_task(complete_cleanup(cleanup()))
    await entered.wait()
    operation.cancel()
    await asyncio.sleep(0)
    operation.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await operation
    assert finished.is_set()


def interpreter(monkeypatch, websocket=None):
    session = SimpleNamespace(
        client_session_id="session",
        websockets_api=websocket or WebsocketsEventsAPI("localhost", 9999),
    )
    instance = BaseConnectedInterpreter(
        prompt="> ",
        commands=[],
        client_session=session,
        repl_state=ReplState(),
    )
    instance.prompt_reader.read_complete_input = AsyncMock(return_value="command")
    instance._enter = AsyncMock()
    instance._exit = AsyncMock()
    instance._loop = AsyncMock()
    instance.command_registry = SimpleNamespace(
        parse_input_string=Mock(),
        dispatch=AsyncMock(return_value=SwitchHomeInterpreterSignal()),
    )
    service = SimpleNamespace(remove_client_session_by_client_session_id=AsyncMock())
    monkeypatch.setattr(interpreter_module, "_client_sessions_service", service)
    monkeypatch.setattr(interpreter_module, "print_error", Mock())
    monkeypatch.setattr(interpreter_module, "print_info", Mock())
    return instance, service


def _listening_interpreter():
    class _ListeningInterpreter(BaseConnectedInterpreter):
        def get_event_handlers(self):
            return {"CUSTOM_EVENT": AsyncMock()}

    websocket = create_autospec(WebsocketsEventsAPI, instance=True)
    websocket.connected = True
    rest_api = SimpleNamespace(
        **{
            method: AsyncMock(return_value=[])
            for method in (
                "get_all_assets",
                "get_all_artifacts",
                "get_all_payloads",
                "get_all_agents",
                "get_all_agent_tasks",
                "get_all_listeners",
                "get_all_listener_templates",
                "get_all_agent_generators",
                "get_all_agent_templates",
            )
        }
    )
    session = SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websocket,
        completion_store=CompletionStore(rest_api, websocket),
    )
    instance = _ListeningInterpreter(
        prompt="> ",
        commands=[],
        client_session=session,
        repl_state=ReplState(),
    )
    return instance, websocket


@pytest.mark.parametrize("phase", ["entry", "dispatch", "cancellation"])
async def test_interpreter_cleanup_runs_after_every_exit(monkeypatch, phase):
    instance, _ = interpreter(monkeypatch)
    cause = (
        asyncio.CancelledError() if phase == "cancellation" else RuntimeError("failed")
    )
    if phase == "entry":
        instance._enter.side_effect = cause
    else:
        instance.command_registry.dispatch.side_effect = cause
    with pytest.raises(type(cause)):
        await instance.run()
    instance._exit.assert_awaited_once()
    # Reporting unhandled errors belongs to the client entrypoint, not the interpreter.
    interpreter_module.print_error.assert_not_called()


async def test_subscriptions_and_exit_hook_all_get_cleanup_after_unsubscribe_failure():
    instance, websocket = _listening_interpreter()
    store = instance.client_session.completion_store
    await store.start()
    try:
        websocket.unsubscribe_from_events.side_effect = OSError("failed")
        instance.on_exit = AsyncMock()
        await instance._enter()
        with pytest.raises(OSError):
            await instance._exit()
        assert websocket.unsubscribe_from_events.await_count == 1
        instance.on_exit.assert_awaited_once()
        assert instance._event_handlers == {}
    finally:
        websocket.unsubscribe_from_events.side_effect = None
        await store.stop()


async def test_exit_hook_runs_before_session_resources_are_released():
    instance, websocket = _listening_interpreter()
    store = instance.client_session.completion_store
    await store.start()
    try:
        seen = {}

        async def on_exit():
            seen["unsubscribed"] = websocket.unsubscribe_from_events.await_count

        instance.on_exit = on_exit
        await instance._enter()
        await instance._exit()
        assert seen == {"unsubscribed": 0}
        assert websocket.unsubscribe_from_events.await_count == 1
    finally:
        await store.stop()


async def test_exit_raises_every_cleanup_failure(monkeypatch):
    instance, websocket = _listening_interpreter()
    store = instance.client_session.completion_store
    await store.start()
    try:
        hook_error = RuntimeError("hook failed")
        unsubscribe_error = OSError("unsubscribe failed")
        instance.on_exit = AsyncMock(side_effect=hook_error)
        websocket.unsubscribe_from_events.side_effect = unsubscribe_error
        await instance._enter()
        with pytest.raises(ExceptionGroup) as raised:
            await instance._exit()
        assert raised.value.exceptions == (hook_error, unsubscribe_error)

        monkeypatch.setattr(interpreter_module, "print_error", Mock())
        instance._run_repl_loop = AsyncMock(return_value=SwitchHomeInterpreterSignal())
        await instance._enter()
        websocket.unsubscribe_from_events.side_effect = unsubscribe_error
        await instance.run()
        reported = [
            call.kwargs["exc"] for call in interpreter_module.print_error.call_args_list
        ]
        assert reported == [hook_error, unsubscribe_error]
    finally:
        websocket.unsubscribe_from_events.side_effect = None
        await store.stop()


@pytest.mark.parametrize("phase", ["prompt", "operation"])
async def test_receiver_failure_interrupts_idle_prompt_even_if_remote_logout_fails(
    connection,  # noqa: F811
    monkeypatch,
    phase,
):
    websocket, socket = connection
    instance, service = interpreter(monkeypatch, websocket)
    waiting = asyncio.Event()

    async def prompt():
        waiting.set()
        await asyncio.Event().wait()

    if phase == "prompt":
        instance.prompt_reader.read_complete_input = prompt
    else:

        async def command(*_args, **_kwargs):
            await prompt()

        instance.command_registry.dispatch.side_effect = command
    service.remove_client_session_by_client_session_id.side_effect = (
        RestAPIOperationError(503, "UNAVAILABLE", "Unavailable", None)
    )
    operation = asyncio.create_task(instance.run())
    await waiting.wait()
    socket.incoming.put_nowait(OSError("connection lost"))
    assert isinstance(await asyncio.wait_for(operation, 1), ExitClientSessionSignal)
    instance._exit.assert_awaited_once()
    service.remove_client_session_by_client_session_id.assert_awaited_once()


@pytest.mark.parametrize("signal_type", [ExitClientSignal, ExitClientSessionSignal])
async def test_intentional_session_close_preserves_exit_command_result(
    connection,  # noqa: F811
    monkeypatch,
    signal_type,
):
    websocket, _ = connection
    instance, service = interpreter(monkeypatch, websocket)

    async def dispatch(*_args, **_kwargs):
        await websocket.close()
        await asyncio.sleep(0)
        return signal_type()

    instance.command_registry.dispatch.side_effect = dispatch
    assert isinstance(await instance.run(), signal_type)
    service.remove_client_session_by_client_session_id.assert_not_awaited()
    instance._exit.assert_awaited_once()


async def test_generators_interpreter_entry_lists_generators_and_templates(monkeypatch):
    import consortium.client.interpreters.generators_interpreter as generators_module
    from consortium.client.interpreters.generators_interpreter import (
        GeneratorsInterpreter,
    )

    generators = [{"agent_generator_id": "gen-1", "parameters": {"host": "127.0.0.1"}}]
    templates = [{"agent_template_id": "tpl-1"}]
    rest_api = SimpleNamespace(
        get_all_assets=AsyncMock(return_value=[]),
        get_all_artifacts=AsyncMock(return_value=[]),
        get_all_payloads=AsyncMock(return_value=[]),
        get_all_agents=AsyncMock(return_value=[]),
        get_all_agent_tasks=AsyncMock(return_value=[]),
        get_all_listeners=AsyncMock(return_value=[]),
        get_all_listener_templates=AsyncMock(return_value=[]),
        get_all_agent_generators=AsyncMock(return_value=generators),
        get_all_agent_templates=AsyncMock(return_value=templates),
    )
    websockets_api = create_autospec(WebsocketsEventsAPI, instance=True)
    websockets_api.connected = True
    session = SimpleNamespace(
        rest_api=rest_api,
        websockets_api=websockets_api,
        completion_store=CompletionStore(rest_api, websockets_api),
    )
    monkeypatch.setattr(generators_module, "display_all_agent_generators", Mock())
    monkeypatch.setattr(generators_module, "display_all_agent_templates", Mock())

    instance = GeneratorsInterpreter(client_session=session, repl_state=ReplState())
    try:
        await session.completion_store.start()
        await instance._enter()

        generators_module.display_all_agent_generators.assert_called_once_with(
            all_agent_generators=generators
        )
        generators_module.display_all_agent_templates.assert_called_once_with(
            all_agent_templates=templates
        )
        assert await instance.resolve_autocomplete(Autocomplete.AGENT_GENERATOR_ID) == [
            "gen-1"
        ]
        assert await instance.resolve_autocomplete(
            Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS
        ) == {"gen-1": {"host": None}}
        assert await instance.resolve_autocomplete(Autocomplete.AGENT_TEMPLATE_ID) == [
            "tpl-1"
        ]
    finally:
        await instance._exit()
        await session.completion_store.stop()
