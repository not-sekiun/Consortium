import asyncio
import collections
import contextlib
import inspect
import io
import json
import re
import sys
import urllib.parse
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import pytest
import yaml
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from pydantic import SecretStr
from rich.console import Console
from websockets.exceptions import ConnectionClosed, ConnectionClosedError
from websockets.frames import Close
from websockets.protocol import State

import consortium.api.events as websocket_module
import consortium.client.client_config as client_config
import consortium.client.client_singletons as client_singletons
import consortium.client.ui.console as client_console
from consortium.api.events import WebsocketsEventsAPI
from consortium.api.exceptions import RestAPIProtocolError
from consortium.api.models.channel_models import ChannelCreditMessageModel
from consortium.api.models.user_models import UserModel
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from consortium.client.client import Client
from consortium.client.models.client_models import ClientConfig, ServerConfig
from consortium.client.models.context_models import AnyContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.base_command import BaseCommand
from tests.client_tests.wire_payloads import wire_payload


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "schema_mismatch: the test expects a server response that does not match its "
        "model",
    )


# A response that does not match its model fails the test, unless it is marked
# `schema_mismatch`. Without this an interpreter reports the error and carries on, and a
# test that only looks at what was sent passes with a fixture the client cannot read.
@pytest.fixture(autouse=True)
def responses_match_their_models(request, monkeypatch):
    mismatches: list[str] = []
    construct = RestAPIProtocolError.__init__

    def recording_init(self, method: str, url: str, status_code: int, message: str):
        construct(self, method, url, status_code, message)
        if "did not match the expected schema" in message:
            mismatches.append(str(self))

    monkeypatch.setattr(RestAPIProtocolError, "__init__", recording_init)
    yield
    if request.node.get_closest_marker("schema_mismatch") is None:
        assert not mismatches, mismatches


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


# In-memory WebSocket double for WebsocketsEventsAPI lifecycle and control tests.
class FakeControlSocket:
    def __init__(self) -> None:
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.sent: asyncio.Queue = asyncio.Queue()
        self.closed = False

    async def recv(self) -> str:
        frame = await self.incoming.get()
        if isinstance(frame, BaseException):
            raise frame
        return json.dumps(frame)

    async def send(self, frame: str) -> None:
        await self.sent.put(json.loads(frame))

    async def close(self) -> None:
        self.closed = True

    def reply(self, data=None) -> None:
        self.incoming.put_nowait(
            {"type": "response", "success": True, "message": "OK", "data": data}
        )

    def error_reply(
        self, code: str = "INVALID_EVENT_TYPE_ERROR", message: str = "Rejected"
    ) -> None:
        self.incoming.put_nowait(
            {
                "type": "response",
                "success": False,
                "errors": [{"code": code, "message": message, "detail": None}],
            }
        )

    def event(self, name: str = "AGENT_UPDATED", data=None) -> None:
        self.incoming.put_nowait(
            {
                "type": "event",
                "event_type": name,
                "message": "Changed",
                "data": data or {},
            }
        )


@pytest.fixture
async def connection(monkeypatch):
    socket = FakeControlSocket()
    monkeypatch.setattr(
        websocket_module.websockets, "connect", AsyncMock(return_value=socket)
    )
    api = WebsocketsEventsAPI("localhost", 9999)
    await api.connect(
        SimpleNamespace(
            issue_websocket_ticket=AsyncMock(
                return_value=WebsocketTicketModel(
                    ticket="ticket", time_to_live_seconds=30
                )
            )
        )
    )
    try:
        yield api, socket
    finally:
        await api.disconnect()


def _rebind_client_console(target: Console, replacement: Console) -> None:
    for module in list(sys.modules.values()):
        if (getattr(module, "__name__", None) or "").startswith(
            "consortium.client"
        ) and getattr(module, "console", None) is target:
            module.console = replacement


# The client's console detects TTY and color support once at import time during
# pytest collection, before `capsys` redirects stdout. In an interactive terminal that
# caches a color system and injects ANSI escape codes into captured output, breaking
# plain substring assertions. Point client modules at a plain console by default; tests
# that assert on rendered styles request the `terminal` fixture instead.
#
# New for every test, as starting the client sets up the console and NO_COLOR.
@pytest.fixture(autouse=True)
def plain_client_console(monkeypatch):
    monkeypatch.setenv("NO_COLOR", "")
    original = client_console.console
    plain = client_console.ClientConsole(
        emoji=False,
        force_terminal=False,
        color_system=None,
        no_color=True,
        legacy_windows=False,
        # Never fold lines: long temporary paths would otherwise be split at
        # arbitrary characters and break substring assertions.
        soft_wrap=True,
    )
    _rebind_client_console(original, plain)
    try:
        yield plain
    finally:
        _rebind_client_console(plain, original)


# The terminal the client prints to. Every client module imports the one shared console
# by name, so each of those names is pointed at a recording console that renders styles
# as a real terminal would: `.export_text()` gives what the user reads,
# `.export_text(styles=True)` what the terminal received.
@pytest.fixture
def terminal():
    recording = client_console.ClientConsole(
        file=io.StringIO(),
        record=True,
        width=200,
        height=60,
        force_terminal=True,
        color_system="truecolor",
        emoji=False,
        legacy_windows=False,
    )
    shared = client_console.console
    _rebind_client_console(shared, recording)
    try:
        yield recording
    finally:
        _rebind_client_console(recording, shared)


# Whether `text` is rendered with a style applied (any style) in the styled output.
def is_styled(styled_output: str, text: str) -> bool:
    return re.search(r"\x1b\[[0-9;]+m" + re.escape(text), styled_output) is not None


# The client reads its configuration from, and saves aliases in, the user's data
# directory. Points both at files under tmp_path, which a test may overwrite.
@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / "client_config.yaml"
    write_client_config(path=path)
    monkeypatch.setattr(client_config, "CLIENT_CONFIG_YAML_FILE", path)
    return path


@pytest.fixture
def alias_file(config_file, tmp_path, monkeypatch):
    path = tmp_path / "aliases.json"
    path.write_text(
        json.dumps({"local_aliases": {}, "global_aliases": {}}), encoding="utf-8"
    )
    monkeypatch.setattr(client_config, "ALIASES_JSON_FILE", path)
    return path


SERVER_DETAILS = {
    "username": "user",
    "password": "secret",
    "remote_host": "localhost",
    "remote_port": 9999,
}


def write_client_config(path: Path, **sections) -> None:
    path.write_text(
        yaml.safe_dump({"servers": {"lab": SERVER_DETAILS}} | sections),
        encoding="utf-8",
    )


def build_client(username: str, password: str) -> Client:
    server = ServerConfig(
        username=username,
        password=password,
        remote_host="localhost",
        remote_port=9999,
    )
    return Client(
        config=ClientConfig(servers={"lab": server}),
        config_path=client_config.CLIENT_CONFIG_YAML_FILE,
        startup_server=("lab", server),
    )


# --- In-memory Consortium server ---------------------------------------------------
#
# Client tests that exercise sessions, interpreters or the Client entry point run the
# real RestAPI, WebsocketsEventsAPI, ClientSession and ClientSessionsService against
# this fake. It sits at the network boundary only (aiohttp.ClientSession and
# websockets.connect), so tests assert on what the client does, never on how it is
# wired internally.

_API_PREFIX = "/api"


class FakeResponse:
    def __init__(self, status: int, body) -> None:
        self.status = status
        self.reason = ""
        self._body = body
        self.content_length = 0 if body is None else None
        self.closed = False
        # A route answered by an async generator function streams its chunks.
        if inspect.isasyncgenfunction(body):
            self.content = SimpleNamespace(iter_chunked=lambda _size: body())

    async def json(self):
        if isinstance(self._body, BaseException):
            raise self._body
        if inspect.iscoroutinefunction(self._body):
            # A route answered by a coroutine: lets a test hold a request open.
            return await self._body()
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc_info) -> bool:
        self.closed = True
        return False


class _Refused:
    def __init__(self, error: BaseException) -> None:
        self.error = error


class FakeHTTPSession:
    def __init__(self, server: FakeServer) -> None:
        self._server = server
        self.headers: dict[str, str] = {}
        self.closed = False
        self.user: str | None = None  # set when this session logs in

    async def close(self) -> None:
        self.closed = True

    def request(self, method: str, url: str, **kwargs):
        return self._server.handle_http(self, method, url, kwargs)


class FakeServerSocket:
    # The server end of an events websocket: acknowledges every control action.

    def __init__(
        self,
        username: str | None,
        send_error: BaseException | None = None,
        rejected_actions: frozenset[str] = frozenset(),
        forbidden_events: frozenset[str] = frozenset(),
    ) -> None:
        self.username = username
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.actions: list[dict] = []
        self.closed = False
        self._send_error = send_error
        self._rejected_actions = rejected_actions
        self.forbidden_events = forbidden_events

    async def recv(self) -> str:
        frame = await self.incoming.get()
        if isinstance(frame, BaseException):
            raise frame
        return json.dumps(frame)

    async def send(self, frame: str) -> None:
        if self._send_error is not None:
            raise self._send_error
        message = json.loads(frame)
        if message["action"] in self._rejected_actions:
            self.incoming.put_nowait(
                {
                    "type": "response",
                    "success": False,
                    "errors": [
                        {
                            "code": "INVALID_EVENT_TYPE_ERROR",
                            "message": "Action rejected",
                            "detail": None,
                        }
                    ],
                }
            )
            return
        forbidden = self.forbidden_events.intersection(message.get("events", ()))
        if message["action"] == "subscribe" and forbidden:
            self.incoming.put_nowait(
                {
                    "type": "response",
                    "success": False,
                    "errors": [
                        {
                            "code": "FORBIDDEN_EVENT_TYPE_ERROR",
                            "message": "Permission required",
                            "detail": {"event": event},
                        }
                        for event in sorted(forbidden)
                    ],
                }
            )
            return
        self.actions.append(message)
        self.incoming.put_nowait(
            {"type": "response", "success": True, "message": "OK", "data": None}
        )

    async def close(self) -> None:
        self.closed = True

    def drop(self) -> None:
        # The server dying mid-session, without a close handshake.
        self.incoming.put_nowait(ConnectionClosedError(None, None))

    def revoke(self) -> None:
        # The server closing the socket of a session whose access it revoked.
        self.incoming.put_nowait(
            ConnectionClosedError(Close(1008, ""), Close(1008, ""), True)
        )

    def push_event(self, event_type: str, data: dict | None = None) -> None:
        self.incoming.put_nowait(
            {
                "type": "event",
                "event_type": event_type,
                "message": event_type,
                "data": data or {},
            }
        )

    def subscribed_events(self) -> collections.Counter:
        # Net subscriptions per event type, as the server would track them.
        counts: collections.Counter = collections.Counter()
        for action in self.actions:
            sign = {"subscribe": 1, "unsubscribe": -1}.get(action["action"], 0)
            for event_type in action.get("events", ()):
                counts[event_type] += sign
        return +counts


class FakeChannelSocket:
    # The server end of a channel websocket. `push` queues a binary message for the
    # client, `close_from_server` queues the server's close and `grant` lets the client
    # send. `input_ended` is set once the client ended its input, which is all an INPUT
    # channel is open for.

    def __init__(self, channel_id: str, direction: str) -> None:
        self.channel_id = channel_id
        self.received: list[bytes] = []
        self.input_ended = False
        self.close_code: int | None = None
        self.state = State.OPEN
        self._direction = direction
        self._outgoing: asyncio.Queue[bytes | str | int] = asyncio.Queue()

    def push(self, message: bytes) -> None:
        self._outgoing.put_nowait(message)

    def grant(self, credit: int) -> None:
        self._outgoing.put_nowait(
            ChannelCreditMessageModel(bytes=credit).model_dump_json()
        )

    def close_from_server(self, code: int) -> None:
        self._outgoing.put_nowait(code)

    async def recv(self) -> bytes | str:
        item = await self._outgoing.get()
        if isinstance(item, int):
            self.state = State.CLOSED
            raise ConnectionClosed(rcvd=Close(item, ""), sent=None)
        return item

    async def send(self, message: bytes | str) -> None:
        if self.state is not State.OPEN:
            raise ConnectionClosed(rcvd=None, sent=None)
        if isinstance(message, bytes):
            self.received.append(message)
        elif json.loads(message)["type"] == "end":
            self.input_ended = True
            if self._direction == "INPUT":
                self.close_from_server(1000)

    async def close(self, code: int = 1000) -> None:
        self.close_code = code
        self.state = State.CLOSED
        self._outgoing.put_nowait(code)


class FakeServer:
    def __init__(self) -> None:
        self.http_sessions: list[FakeHTTPSession] = []
        self.sockets: list[FakeServerSocket] = []
        self.channel_sockets: list[FakeChannelSocket] = []
        # Messages (bytes) and a close code (int) each channel's socket sends as soon
        # as it opens, by channel ID.
        self.channel_scripts: dict[str, list[bytes | int]] = {}
        # Handshake failures for single channels, by channel ID.
        self.channel_open_errors: dict[str, BaseException] = {}
        # False stands for a server whose inbound buffers are full.
        self.grants_channel_credit = True
        self.requests: list[tuple[str, str, str | None]] = []
        self.logins: list[dict] = []
        self.responses: list[FakeResponse] = []
        self.request_kwargs: list[tuple[str, str, dict]] = []
        # Socket failure modes: refuse the handshake, fail every send, or reply with an
        # error to the named control actions or to subscribing to the named events.
        self.socket_open_error: BaseException | None = None
        self.socket_send_error: BaseException | None = None
        self.rejected_socket_actions: frozenset[str] = frozenset()
        self.forbidden_events: frozenset[str] = frozenset()
        self._overrides: dict[tuple[str, str, str | None], tuple[int, object]] = {}
        self._tokens: dict[str, str] = {}
        self._tickets: dict[str, str] = {}

    def respond(
        self,
        method: str,
        path: str,
        status: int = 200,
        body=None,
        user: str | None = None,
    ) -> None:
        # Overrides one route, for every user or only for requests made as `user`.
        # `body` may be an exception raised while the client reads the response, a
        # coroutine function to await for it, or an async generator function that
        # streams it.
        self._overrides[(method, path, user)] = (status, body)

    # Fails the request itself with `error`, before any response exists.
    def refuse(
        self,
        method: str,
        path: str,
        error: BaseException,
        user: str | None = None,
    ) -> None:
        self._overrides[(method, path, user)] = (0, _Refused(error))

    def fail(
        self,
        method: str,
        path: str,
        status: int,
        code: str,
        message: str,
        detail=None,
        user: str | None = None,
    ) -> None:
        error = {"code": code, "message": message}
        if detail is not None:
            error["detail"] = detail
        self.respond(method, path, status, {"error": error}, user=user)

    def calls(self, method: str, path: str, user: str | None = None) -> int:
        return sum(
            1
            for call_method, call_path, call_user in self.requests
            if (call_method, call_path) == (method, path)
            and (user is None or call_user == user)
        )

    # The keyword arguments (json, data, params) of each matching request.
    def bodies(self, method: str, path: str) -> list[dict]:
        return [
            kwargs for (m, p, kwargs) in self.request_kwargs if (m, p) == (method, path)
        ]

    def http_sessions_of(self, user: str) -> list[FakeHTTPSession]:
        return [session for session in self.http_sessions if session.user == user]

    def sockets_of(self, user: str) -> list[FakeServerSocket]:
        return [socket for socket in self.sockets if socket.username == user]

    def handle_http(self, http_session, method, url, kwargs):
        path = urllib.parse.urlsplit(url).path.removeprefix(_API_PREFIX)
        authorization = http_session.headers.get("Authorization", "")
        user = self._tokens.get(authorization.removeprefix("Bearer "))
        if path == "/login":
            self.logins.append(dict(kwargs.get("data", {})))
            user = http_session.user = self.logins[-1].get("username")
        self.requests.append((method, path, user))
        self.request_kwargs.append((method, path, kwargs))

        override = self._overrides.get(
            (method, path, user), self._overrides.get((method, path, None))
        )
        status, body = (
            override if override is not None else self._default(method, path, user)
        )
        if isinstance(body, _Refused):
            raise body.error
        response = FakeResponse(status, body)
        self.responses.append(response)
        return response

    def _default(self, method: str, path: str, user: str | None) -> tuple[int, object]:
        if path == "/login":
            token = f"token-{len(self._tokens)}"
            self._tokens[token] = user
            return 200, {"token_type": "bearer", "access_token": token}
        if path == "/ws/tickets":
            ticket = f"ticket-{len(self._tickets)}"
            self._tickets[ticket] = user
            return 200, {"ticket": ticket, "time_to_live_seconds": 30}
        if path == "/server/release":
            return 200, {
                "version": "0.1.0",
                "codename": "Test",
                "datetime_released": None,
            }
        if path == "/users/me":
            return 200, wire_payload(
                UserModel, username=user or "", role={"name": "ADMIN"}
            )
        # Every collection, such as `/agents`.
        if method == "GET" and (path.count("/") == 1 or path == "/ws/channels"):
            return 200, []
        return 204, None

    async def open_socket(
        self, url: str, **_kwargs
    ) -> FakeServerSocket | FakeChannelSocket:
        if self.socket_open_error is not None:
            raise self.socket_open_error
        split_url = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(split_url.query)
        channel_id = split_url.path.removeprefix(f"{_API_PREFIX}/ws/channels/")
        if channel_id != split_url.path:
            self._tickets.pop(query["ticket"][0])
            if channel_id in self.channel_open_errors:
                raise self.channel_open_errors[channel_id]
            _status, channel = self._overrides[
                ("GET", f"/ws/channels/{channel_id}", None)
            ]
            channel_socket = FakeChannelSocket(
                channel_id=channel_id, direction=channel["direction"]
            )
            if channel["direction"] != "OUTPUT" and self.grants_channel_credit:
                channel_socket.grant(credit=channel["capacity"])
            for item in self.channel_scripts.get(channel_id, ()):
                if isinstance(item, int):
                    channel_socket.close_from_server(item)
                else:
                    channel_socket.push(item)
            self.channel_sockets.append(channel_socket)
            return channel_socket
        socket = FakeServerSocket(
            self._tickets.pop(query["ticket"][0], None),
            send_error=self.socket_send_error,
            rejected_actions=self.rejected_socket_actions,
            forbidden_events=self.forbidden_events,
        )
        self.sockets.append(socket)
        return socket


@pytest.fixture
def fake_server(monkeypatch) -> FakeServer:
    server = FakeServer()

    def new_http_session(*_args, **_kwargs) -> FakeHTTPSession:
        http_session = FakeHTTPSession(server)
        server.http_sessions.append(http_session)
        return http_session

    monkeypatch.setattr(aiohttp, "ClientSession", new_http_session)
    monkeypatch.setattr(websocket_module.websockets, "connect", server.open_socket)
    return server


@pytest.fixture
async def client_sessions(fake_server):
    # The client's real sessions service: everything that reads it (commands,
    # interpreters, the Client) sees the sessions a test creates through it.
    service = client_singletons.client_sessions_service
    assert service.get_all() == []
    try:
        yield service
    finally:
        service.servers = {}
        for session in service.get_all():
            with contextlib.suppress(Exception):
                await service.delete(client_session_id=session.client_session_id)


async def connect_session(service, username: str = "operator"):
    return await service.create(
        username=username,
        password=SecretStr(f"{username}-password"),
        remote_host="localhost",
        remote_port=9999,
        use_tls=False,
        tls_ca_file=None,
    )


# Feeds lines to the real prompt as if typed, for the duration of the block; the
# yielded function types more. Use it in the test body, not a fixture: prompt_toolkit
# keeps the input in a context variable, which a fixture would set outside the test's
# task. An interpreter keeps the input it first prompted on, so running one interpreter
# several times needs one block around all of its runs.
@contextlib.contextmanager
def typed_input(*lines: str):
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=DummyOutput()),
    ):

        def type_lines(*more: str) -> None:
            pipe_input.send_text("".join(f"{line}\r" for line in more))

        type_lines(*lines)
        yield type_lines


class _ProbeCommand(BaseCommand[AnyContext]):
    # Holds a running interpreter inside a command so a test can act on it live.
    name = "probe"

    def __init__(self, entered: asyncio.Event, release: asyncio.Event) -> None:
        super().__init__()
        self._entered = entered
        self._release = release

    async def run(self, context: AnyContext) -> InterpreterSignal:
        self._entered.set()
        await self._release.wait()
        return ContinueSignal()


# Runs `interpreter` through its real entry and prompt for the duration of the block.
# The block starts once the interpreter has entered and is inside a command; on leaving,
# `exit_line` is typed and the run awaited. `outcome.signal` holds what the run returned.
@contextlib.asynccontextmanager
async def running(interpreter, exit_line: str = "exit"):
    entered, release = asyncio.Event(), asyncio.Event()
    interpreter.register_command(_ProbeCommand(entered, release))
    outcome = SimpleNamespace(signal=None)
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=DummyOutput()),
    ):
        pipe_input.send_text("probe\r")
        run = asyncio.create_task(interpreter.run())
        entered_wait = asyncio.create_task(entered.wait())
        try:
            await asyncio.wait(
                {run, entered_wait}, timeout=5, return_when=asyncio.FIRST_COMPLETED
            )
            if run.done():
                raise AssertionError(
                    f"interpreter left before entering: {run.result()}"
                )
            assert entered.is_set(), "interpreter did not enter within 5s"
            yield outcome
        finally:
            entered_wait.cancel()
            release.set()
            pipe_input.send_text(f"{exit_line}\r")
            outcome.signal = await asyncio.wait_for(run, 5)


# Awaits `check()` until truthy: for client state that updates on pushed server events.
async def eventually(check, timeout: float = 2.0):
    deadline = asyncio.get_running_loop().time() + timeout
    while not (result := await check()):
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"condition not met within {timeout}s: {result!r}")
        await asyncio.sleep(0.01)
    return result


def make_rest_stub(**overrides) -> SimpleNamespace:
    methods = {
        method: AsyncMock(return_value=[])
        for method in (
            "get_all_assets",
            "get_all_artifacts",
            "get_all_payloads",
            "get_all_stages",
            "get_all_agents",
            "get_all_tasks",
            "get_all_channels",
            "get_all_listeners",
            "get_all_listener_templates",
            "get_all_agent_generators",
            "get_all_agent_templates",
            "get_all_users",
            "get_all_user_accounts",
            "get_all_roles",
            "get_all_remote_providers",
        )
    }
    methods.update(overrides)
    stub = SimpleNamespace(**methods)
    return stub
