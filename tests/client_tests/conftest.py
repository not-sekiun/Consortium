import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock

import aiohttp
import pytest
from pydantic import SecretStr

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
