import asyncio

import pytest
from pydantic import SecretStr

from consortium.api._lifecycle import complete_cleanup
from consortium.api.exceptions import (
    InvalidRestAPICredentialsError,
    InvalidServerRestAPILoginResponseError,
    RestAPIOperationError,
)
from consortium.api.models.repository_models import AssetModel
from consortium.api.rest import RestAPI
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ExitClientSessionSignal,
    ExitClientSignal,
    InterpreterSignal,
)
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter
from consortium.client.utils.repository_resource_command_utils import (
    download_resource_stream_to_file,
)
from tests.client_tests.conftest import connect_session, running, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

# Who owns and releases each transport: the REST API's HTTP session and responses, the
# events websocket, and the subscriptions an interpreter holds. Every failure is caused
# from the server side of the in-memory server, and every check is on what the server
# saw closed or released.


def _rest_api() -> RestAPI:
    return RestAPI(
        username="operator",
        password=SecretStr("operator-password"),
        remote_host="localhost",
        remote_port=9999,
    )


# A route body that raises `error` while the client reads the response.
def _raising(error: BaseException):
    async def body():
        raise error

    return body


# REST API


@pytest.mark.parametrize(
    ("status", "body", "error_type"),
    [
        (401, None, InvalidRestAPICredentialsError),
        (
            503,
            {"error": {"code": "UNAVAILABLE", "message": "Try later"}},
            RestAPIOperationError,
        ),
        (200, {}, InvalidServerRestAPILoginResponseError),
    ],
)
async def test_failed_login_releases_the_http_session_and_response(
    fake_server, status, body, error_type
):
    fake_server.respond("POST", "/login", status, body)
    api = _rest_api()

    with pytest.raises(error_type):
        await api.connect()

    assert not api.logged_in
    assert api.json_web_token is None
    (http_session,) = fake_server.http_sessions
    assert http_session.closed
    assert "Authorization" not in http_session.headers
    assert all(response.closed for response in fake_server.responses)


async def test_cancelled_login_releases_the_http_session_without_wrapping(fake_server):
    cancelled = asyncio.CancelledError()
    fake_server.respond("POST", "/login", 200, _raising(cancelled))
    api = _rest_api()

    with pytest.raises(asyncio.CancelledError) as raised:
        await api.connect()

    assert raised.value is cancelled
    assert fake_server.http_sessions[0].closed
    assert all(response.closed for response in fake_server.responses)


async def test_failed_logout_still_closes_locally_and_disconnect_is_idempotent(
    fake_server,
):
    fake_server.fail("POST", "/logout", 503, "UNAVAILABLE", "Try later")
    api = _rest_api()
    await api.connect()

    with pytest.raises(RestAPIOperationError):
        await api.disconnect()

    assert not api.logged_in
    assert api.json_web_token is None
    (http_session,) = fake_server.http_sessions
    assert http_session.closed
    assert http_session.headers == {}
    requests_made = len(fake_server.requests)
    await api.disconnect()
    assert len(fake_server.requests) == requests_made


async def test_a_disconnected_rest_api_reconnects_on_a_fresh_http_session(fake_server):
    api = _rest_api()
    await api.connect()
    await api.disconnect()

    await api.connect()

    assert api.logged_in
    first, second = fake_server.http_sessions
    assert first.closed
    assert not second.closed
    assert second.headers == {"Authorization": f"Bearer {api.json_web_token}"}


async def test_rest_api_async_context_manager_connects_and_disconnects(fake_server):
    async with _rest_api() as api:
        assert api.logged_in
        await api.get_all_assets()
        assert fake_server.calls("GET", "/assets/all", user="operator") == 1

    assert not api.logged_in
    assert api.json_web_token is None
    assert fake_server.calls("POST", "/logout", user="operator") == 1
    (http_session,) = fake_server.http_sessions
    assert http_session.closed
    assert http_session.headers == {}


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_rest_api_async_context_manager_disconnects_on_body_error(
    fake_server, error_type
):
    cause = error_type("boom")
    with pytest.raises(error_type) as raised:
        async with _rest_api() as api:
            raise cause

    assert raised.value is cause
    assert not api.logged_in
    assert fake_server.calls("POST", "/logout", user="operator") == 1
    (http_session,) = fake_server.http_sessions
    assert http_session.closed


@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_rest_api_async_context_manager_preserves_body_error_if_logout_fails(
    fake_server, error_type
):
    fake_server.fail("POST", "/logout", 503, "UNAVAILABLE", "Try later")
    cause = error_type("boom")

    with pytest.raises(error_type) as raised:
        async with _rest_api() as api:
            raise cause

    assert raised.value is cause
    assert any("Try later" in note for note in getattr(raised.value, "__notes__", ()))
    assert not api.logged_in
    (http_session,) = fake_server.http_sessions
    assert http_session.closed


async def test_rest_api_async_context_manager_raises_logout_error_on_normal_exit(
    fake_server,
):
    fake_server.fail("POST", "/logout", 503, "UNAVAILABLE", "Try later")

    with pytest.raises(RestAPIOperationError) as raised:
        async with _rest_api() as api:
            assert api.logged_in

    assert raised.value.status_code == 503
    assert not api.logged_in
    (http_session,) = fake_server.http_sessions
    assert http_session.closed


async def test_rest_api_async_context_manager_cleans_up_on_failed_login(fake_server):
    fake_server.respond("POST", "/login", 401)
    api = _rest_api()

    with pytest.raises(InvalidRestAPICredentialsError):
        async with api:
            raise AssertionError("unreachable")

    assert not api.logged_in
    assert fake_server.calls("POST", "/logout") == 0
    (http_session,) = fake_server.http_sessions
    assert http_session.closed


async def test_rest_api_async_context_manager_can_be_reentered(fake_server):
    api = _rest_api()

    async with api as first:
        assert first is api
        assert api.logged_in

    async with api as second:
        assert second is api
        assert api.logged_in

    assert not api.logged_in
    assert fake_server.calls("POST", "/login") == 2
    assert fake_server.calls("POST", "/logout") == 2
    assert len(fake_server.http_sessions) == 2
    assert all(session.closed for session in fake_server.http_sessions)


@pytest.mark.parametrize(
    ("kind", "path"),
    [
        ("asset", "/assets/download/resource"),
        ("artifact", "/artifacts/download/resource"),
        ("payload", "/payloads/download/resource"),
    ],
)
async def test_closing_a_download_stream_releases_its_response(fake_server, kind, path):
    async def chunks():
        yield b"first"
        await asyncio.Event().wait()

    fake_server.respond("GET", path, 200, chunks)
    api = _rest_api()
    await api.connect()

    stream = getattr(api, f"download_{kind}_by_resource_id")("resource")
    assert await anext(stream) == b"first"
    await stream.aclose()

    assert fake_server.responses[-1].closed
    await api.disconnect()


async def test_a_failed_file_write_releases_the_stream_and_keeps_the_destination(
    fake_server, tmp_path, monkeypatch
):
    async def chunks():
        yield b"first"
        yield b"second"

    fake_server.respond("GET", "/assets/download/resource", 200, chunks)
    api = _rest_api()
    await api.connect()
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

    # The disk failing mid-download: only writes to the partial file fail.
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
    assert fake_server.responses[-1].closed
    await api.disconnect()


async def test_a_cancelled_file_download_releases_the_stream_and_removes_the_partial(
    fake_server, tmp_path
):
    waiting = asyncio.Event()

    async def chunks():
        yield b"first"
        waiting.set()
        await asyncio.Event().wait()

    fake_server.respond("GET", "/assets/download/resource", 200, chunks)
    api = _rest_api()
    await api.connect()
    output = tmp_path / "resource"

    operation = asyncio.create_task(
        download_resource_stream_to_file(
            api.download_asset_by_resource_id("resource"), output
        )
    )
    await asyncio.wait_for(waiting.wait(), 5)
    operation.cancel()
    with pytest.raises(asyncio.CancelledError):
        await operation

    assert not output.exists()
    assert list(tmp_path.glob("*.partial")) == []
    assert fake_server.responses[-1].closed
    await api.disconnect()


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


# Client sessions


@pytest.mark.parametrize("failure_phase", ["login", "websocket", "subscription"])
@pytest.mark.parametrize("error_type", [RuntimeError, asyncio.CancelledError])
async def test_a_partially_connected_session_releases_its_transports_and_login(
    client_sessions, fake_server, failure_phase, error_type
):
    cause = error_type("failed")
    if failure_phase == "login":
        fake_server.respond("POST", "/login", 200, _raising(cause))
    elif failure_phase == "websocket":
        fake_server.socket_open_error = cause
    else:
        # The completion store's subscription is the first message the client sends.
        fake_server.socket_send_error = cause

    with pytest.raises(error_type) as raised:
        await connect_session(client_sessions)

    assert raised.value is cause
    assert client_sessions.get_all_client_sessions() == []
    assert all(http_session.closed for http_session in fake_server.http_sessions)
    assert all(socket.closed for socket in fake_server.sockets)
    # A failure after login logs the server-side session out rather than leaving it.
    expected_logouts = 0 if failure_phase == "login" else 1
    assert fake_server.calls("POST", "/logout") == expected_logouts


async def test_completions_are_served_while_connected_and_stop_on_disconnect(
    client_sessions, fake_server
):
    asset_id = "6f1e2d3c-4b5a-4968-8776-5a4b3c2d1e01"
    fake_server.respond(
        "GET", "/assets/all", body=[wire_payload(AssetModel, resource_id=asset_id)]
    )
    session = await connect_session(client_sessions)

    assert await session.completion_store.get(Autocomplete.ASSET_ID) == [asset_id]
    assert fake_server.calls("GET", "/assets/all") == 1

    await client_sessions.remove_client_session_by_client_session_id(
        session.client_session_id
    )

    assert not session.connected
    (socket,) = fake_server.sockets
    assert socket.closed
    # Disconnecting closes the socket rather than unsubscribing event by event.
    assert not any(action["action"] == "unsubscribe" for action in socket.actions)
    assert fake_server.calls("POST", "/logout", user="operator") == 1
    # A stopped store answers from nothing and fetches nothing.
    fake_server.respond("GET", "/agents/all", body=[{"agent_id": "agent-1"}])
    assert await session.completion_store.get(Autocomplete.AGENT_ID) == []
    assert fake_server.calls("GET", "/agents/all") == 0


async def test_removing_a_session_whose_logout_fails_still_removes_and_closes_it(
    client_sessions, fake_server
):
    fake_server.fail("POST", "/logout", 503, "UNAVAILABLE", "Unavailable")
    session = await connect_session(client_sessions)

    with pytest.raises(RestAPIOperationError):
        await client_sessions.remove_client_session_by_client_session_id(
            session.client_session_id
        )

    assert client_sessions.get_all_client_sessions() == []
    assert not session.connected
    assert all(http_session.closed for http_session in fake_server.http_sessions)
    assert all(socket.closed for socket in fake_server.sockets)


# Interpreter subscriptions and cleanup


class _ListeningInterpreter(BaseConnectedInterpreter):
    # Holds its own event subscription, and records or fails its lifecycle hooks.
    def __init__(self, session, enter_error=None, exit_error=None, commands=()):
        super().__init__(
            prompt="> ",
            commands=[ExitCommand, *commands],
            client_session=session,
            repl_state=ReplState(),
        )
        self.enter_error = enter_error
        self.exit_error = exit_error
        self.exits = 0
        self.received: list[dict] = []

    def get_event_handlers(self):
        async def on_custom_event(event):
            self.received.append(event)

        return {"START_SERVER": on_custom_event}

    async def on_enter(self) -> None:
        if self.enter_error is not None:
            raise self.enter_error

    async def on_exit(self) -> None:
        self.exits += 1
        if self.exit_error is not None:
            raise self.exit_error


def _failing_command(error: BaseException):
    class FailingCommand(BaseConnectedCommand):
        name = "fail"

        async def run(self, context: ConnectedContext) -> InterpreterSignal:
            raise error

    return FailingCommand


def _custom_subscriptions(fake_server) -> int:
    return fake_server.sockets_of("operator")[0].subscribed_events()["START_SERVER"]


@pytest.mark.parametrize("phase", ["entry", "command", "cancellation"])
async def test_an_interpreter_releases_its_subscriptions_however_it_exits(
    client_sessions, fake_server, capsys, phase
):
    session = await connect_session(client_sessions)
    cause = (
        asyncio.CancelledError() if phase == "cancellation" else RuntimeError("boom")
    )
    interpreter = _ListeningInterpreter(
        session,
        enter_error=cause if phase == "entry" else None,
        commands=[] if phase == "entry" else [_failing_command(cause)],
    )

    with typed_input("fail"), pytest.raises(type(cause)):
        await asyncio.wait_for(interpreter.run(), 5)

    assert interpreter.exits == 1
    assert _custom_subscriptions(fake_server) == 0
    # Unhandled errors are reported once, by the client entrypoint, not here.
    assert "boom" not in capsys.readouterr().out


async def test_exit_hook_runs_while_the_interpreter_is_still_subscribed(
    client_sessions, fake_server
):
    session = await connect_session(client_sessions)
    socket = fake_server.sockets_of("operator")[0]
    seen = {}

    class _Recording(_ListeningInterpreter):
        async def on_exit(self) -> None:
            seen["subscribed"] = socket.subscribed_events()["START_SERVER"]

    async with running(_Recording(session)):
        assert _custom_subscriptions(fake_server) == 1

    assert seen == {"subscribed": 1}
    assert _custom_subscriptions(fake_server) == 0


async def test_every_cleanup_failure_is_reported_and_handlers_are_still_dropped(
    client_sessions, fake_server, capsys
):
    fake_server.rejected_socket_actions = frozenset({"unsubscribe"})
    session = await connect_session(client_sessions)
    interpreter = _ListeningInterpreter(session, exit_error=RuntimeError("hook failed"))

    async with running(interpreter) as outcome:
        pass

    # A failed cleanup is reported, not raised: the user's exit still goes through.
    assert isinstance(outcome.signal, ExitClientSignal)
    assert interpreter.exits == 1
    output = capsys.readouterr().out
    assert "hook failed" in output
    assert "Action rejected" in output
    # The server kept the subscription, but the client no longer runs the handler.
    fake_server.sockets_of("operator")[0].push_event("START_SERVER")
    await asyncio.sleep(0.05)
    assert interpreter.received == []


class _BlockingCommand(BaseConnectedCommand):
    name = "block"

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


@pytest.mark.parametrize("phase", ["prompt", "command"])
async def test_a_lost_websocket_interrupts_the_interpreter_even_if_logout_fails(
    client_sessions, fake_server, capsys, phase
):
    fake_server.fail("POST", "/logout", 503, "UNAVAILABLE", "Logout unavailable")
    session = await connect_session(client_sessions)
    interpreter = _ListeningInterpreter(session, commands=[_BlockingCommand])

    # Idle at the prompt, or busy in a command that never finishes.
    with typed_input(*(["block"] if phase == "command" else [])):
        run = asyncio.create_task(interpreter.run())
        await asyncio.sleep(0.05)
        fake_server.sockets_of("operator")[0].drop()
        signal = await asyncio.wait_for(run, 5)

    assert isinstance(signal, ExitClientSessionSignal)
    assert interpreter.exits == 1
    assert client_sessions.get_all_client_sessions() == []
    assert fake_server.calls("POST", "/logout", user="operator") == 1
    assert "Logout unavailable" in capsys.readouterr().out


@pytest.mark.parametrize("signal_type", [ExitClientSignal, ExitClientSessionSignal])
async def test_a_command_that_closes_the_websocket_itself_keeps_its_result(
    client_sessions, fake_server, signal_type
):
    session = await connect_session(client_sessions)

    class CloseAndLeave(BaseConnectedCommand):
        name = "leave"

        async def run(self, context: ConnectedContext) -> InterpreterSignal:
            await context.client_session.websockets_api.disconnect()
            await asyncio.sleep(0)
            return signal_type()

    interpreter = _ListeningInterpreter(session, commands=[CloseAndLeave])

    with typed_input("leave"):
        signal = await asyncio.wait_for(interpreter.run(), 5)

    # An intentional close is not a lost connection: nothing is torn down for it.
    assert isinstance(signal, signal_type)
    assert interpreter.exits == 1
    assert client_sessions.get_all_client_sessions() == [session]
    assert fake_server.calls("POST", "/logout", user="operator") == 0
