import asyncio
import contextlib
import json
import urllib.parse
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from prompt_toolkit.application import create_app_session
from prompt_toolkit.input import create_pipe_input
from prompt_toolkit.output import DummyOutput
from pydantic import SecretStr

import consortium.client.client_singletons as client_singletons
import consortium.client.client_websockets_events_api as websocket_module
from consortium.client.client_rest_api import RestAPI
from consortium.client.client_websockets_events_api import WebsocketsEventsAPI


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class FakeControlSocket:
    """In-memory WebSocket double for WebsocketsEventsAPI lifecycle and control tests."""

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

    def error_reply(self, code: str = "REJECTED", message: str = "Rejected") -> None:
        self.incoming.put_nowait(
            {
                "type": "response",
                "success": False,
                "errors": [{"code": code, "message": message}],
            }
        )

    def event(self, name: str = "CHANGED", data=None) -> None:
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
            issue_websocket_ticket=AsyncMock(return_value={"ticket": "ticket"})
        )
    )
    try:
        yield api, socket
    finally:
        await api.close()


def build_rest_transport(monkeypatch, *, json_return: dict | None = None):
    response = MagicMock(spec=aiohttp.ClientResponse)
    response.status = 200
    response.reason = "OK"
    response.content_length = None
    response.json = AsyncMock(return_value={} if json_return is None else json_return)
    response.__aenter__.return_value = response
    session = Mock(closed=False)
    session.headers = {}

    async def close():
        session.closed = True

    session.close = AsyncMock(side_effect=close)
    session.request.return_value = response
    session_factory = Mock(return_value=session)
    monkeypatch.setattr(aiohttp, "ClientSession", session_factory)
    api = RestAPI(
        username="user",
        password=SecretStr("password"),
        remote_host="localhost",
        remote_port=9999,
    )
    session_factory.assert_not_called()
    return api, session, response


@pytest.fixture
def transport(monkeypatch):
    return build_rest_transport(monkeypatch, json_return={})


@pytest.fixture
def rest_transport(monkeypatch):
    return build_rest_transport(
        monkeypatch, json_return={"token_type": "bearer", "access_token": "token"}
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

    async def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc_info) -> bool:
        return False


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
    """The server end of an events websocket: acknowledges every control action."""

    def __init__(self, username: str | None) -> None:
        self.username = username
        self.incoming: asyncio.Queue = asyncio.Queue()
        self.actions: list[dict] = []
        self.closed = False

    async def recv(self) -> str:
        frame = await self.incoming.get()
        if isinstance(frame, BaseException):
            raise frame
        return json.dumps(frame)

    async def send(self, frame: str) -> None:
        message = json.loads(frame)
        self.actions.append(message)
        self.incoming.put_nowait(
            {"type": "response", "success": True, "message": "OK", "data": None}
        )

    async def close(self) -> None:
        self.closed = True

    def drop(self) -> None:
        # The server going away mid-session.
        self.incoming.put_nowait(ConnectionResetError("server went away"))


class FakeServer:
    def __init__(self) -> None:
        self.http_sessions: list[FakeHTTPSession] = []
        self.sockets: list[FakeServerSocket] = []
        self.requests: list[tuple[str, str, str | None]] = []
        self.logins: list[dict] = []
        self._overrides: dict[tuple[str, str, str | None], tuple[int, object]] = {}
        self._tokens: dict[str, str] = {}
        self._tickets: dict[str, str] = {}

    def respond(
        self,
        method: str,
        path: str,
        status: int = 200,
        body=None,
        *,
        user: str | None = None,
    ) -> None:
        """Override one route, for every user or only for requests made as `user`.

        `body` may be an exception: aiohttp errors are raised from the request itself,
        anything else from `response.json()` (a malformed body).
        """
        self._overrides[(method, path, user)] = (status, body)

    def fail(
        self,
        method: str,
        path: str,
        status: int,
        code: str,
        message: str,
        detail=None,
        *,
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

        override = self._overrides.get(
            (method, path, user), self._overrides.get((method, path, None))
        )
        status, body = override if override is not None else self._default(path, user)
        if isinstance(body, aiohttp.ClientError):
            raise body
        return FakeResponse(status, body)

    def _default(self, path: str, user: str | None) -> tuple[int, object]:
        if path == "/login":
            token = f"token-{len(self._tokens)}"
            self._tokens[token] = user
            return 200, {"token_type": "bearer", "access_token": token}
        if path == "/ws/ticket":
            ticket = f"ticket-{len(self._tickets)}"
            self._tickets[ticket] = user
            return 200, {"ticket": ticket}
        if path == "/server/release":
            return 200, {
                "version": "0.1.0",
                "codename": "Test",
                "datetime_released": None,
            }
        if path == "/users/me":
            return 200, {"username": user, "role": {"name": "ADMIN"}}
        if path.endswith("/all"):
            return 200, []
        return 204, None

    async def open_socket(self, url: str, **_kwargs) -> FakeServerSocket:
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        socket = FakeServerSocket(self._tickets.pop(query["ticket"][0], None))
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
    assert service.get_all_client_sessions() == []
    try:
        yield service
    finally:
        for session in service.get_all_client_sessions():
            with contextlib.suppress(Exception):
                await service.remove_client_session_by_client_session_id(
                    client_session_id=session.client_session_id
                )


async def connect_session(service, username: str = "operator"):
    return await service.create_client_session(
        username=username,
        password=SecretStr(f"{username}-password"),
        remote_host="localhost",
        remote_port=9999,
    )


@contextlib.contextmanager
def typed_input(*lines: str):
    """Feed lines to the real prompt as if typed, for the duration of the block.

    Use it inside the test body: prompt_toolkit keeps the input in a context variable,
    which a fixture would set outside the task the test runs in.
    """
    with (
        create_pipe_input() as pipe_input,
        create_app_session(input=pipe_input, output=DummyOutput()),
    ):
        pipe_input.send_text("".join(f"{line}\r" for line in lines))
        yield


def make_rest_stub(**overrides) -> SimpleNamespace:
    methods = {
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
            "get_all_users_info",
            "get_all_user_accounts",
        )
    }
    methods.update(overrides)
    return SimpleNamespace(**methods)
