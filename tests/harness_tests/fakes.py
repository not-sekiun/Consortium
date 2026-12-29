import asyncio
import contextlib
import itertools
import socket
import ssl
import uuid
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from typing import Any

from aiohttp import web
from langchain.messages import AIMessage
from langchain.tools import tool
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import BaseMessage, SystemMessage
from langchain_core.outputs import ChatResult
from pydantic import Field, SecretStr

from consortium.harness.config import HarnessConfig, ServerConfig
from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk
from tests.tls_helpers import TLS_CERTIFICATE, TLS_KEY

_call_ids = itertools.count(1)


class ScriptedModel(GenericFakeChatModel):
    """A chat model that answers with the given messages, tool calls included, and
    records the messages and the system prompt each answer was asked for."""

    prompts: list[list[BaseMessage]] = Field(default_factory=list)
    system_prompts: list[str] = Field(default_factory=list)

    @classmethod
    def replying(cls, *replies: str | AIMessage) -> ScriptedModel:
        messages = [
            AIMessage(content=reply) if isinstance(reply, str) else reply
            for reply in replies
        ]
        return cls(messages=iter(messages))

    def bind_tools(self, tools: Any, **kwargs: Any) -> ScriptedModel:
        return self

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        system = [m for m in messages if isinstance(m, SystemMessage)]
        self.system_prompts.append("\n".join(m.text for m in system))
        self.prompts.append([m for m in messages if m not in system])
        return super()._generate(messages, *args, **kwargs)


def harness_config(
    *, history: dict[str, Any] | None = None, **permissions: Any
) -> HarnessConfig:
    """A valid harness config, with these settings in its `permissions:` block and,
    if given, its `history:` block."""
    # No audit log unless a test asks for one: it would be written to the disk.
    return HarnessConfig.model_validate(
        {
            "llm": {"provider": "ollama", "model": "fake"},
            "permissions": {"audit_log": None, **permissions},
            "history": history or {},
        }
    )


def tool_calls(*calls: tuple[str, dict[str, Any]]) -> AIMessage:
    """A model turn that makes these tool calls, each with a new ID."""
    return AIMessage(
        content="",
        tool_calls=[
            {"name": name, "args": args, "id": f"call-{next(_call_ids)}"}
            for name, args in calls
        ],
    )


def tool_call(name: str, args: dict[str, Any]) -> AIMessage:
    return tool_calls((name, args))


def _stated_risk(args: Mapping[str, Any]) -> Classification:
    level = Risk(args["command"].split()[0])
    return Classification(level, f"The command says it is {level}.")


# For tests that run calls of every risk, forbidden ones included: the real tools
# would carry them out.
@risk(_stated_risk)
@tool
def act(command: str) -> str:
    """Do nothing. The first word of the command is the call's risk."""
    return f"Did: {command}"


class FakeConsortiumServer:
    """Minimal loopback HTTP server speaking the Consortium REST endpoints used by
    the harness, so tests exercise the real `RestAPI` and `ServerSession`."""

    def __init__(self) -> None:
        self.logins: list[tuple[str, str]] = []
        self.logouts: list[str] = []
        self.active_tokens: set[str] = set()
        self.login_started: asyncio.Event | None = None
        self.login_gate: asyncio.Event | None = None
        self.release_started: asyncio.Event | None = None
        self.release_gate: asyncio.Event | None = None
        self.logout_status = 200
        # What a login is answered with, in place of a token.
        self.login_response: web.Response | None = None
        self.release_calls = 0

    def build_app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/api/login", self._login)
        app.router.add_post("/api/logout", self._logout)
        app.router.add_get("/api/server/release", self._release)
        app.router.add_get("/api/listeners", self._listeners)
        app.router.add_get("/api/users/me", self._me)
        app.router.add_get("/api/agents", self._agents)
        return app

    def _check_auth(self, request: web.Request) -> str:
        header = request.headers.get("Authorization", "")
        prefix = "Bearer "
        if not header.startswith(prefix):
            raise web.HTTPUnauthorized()
        token = header.removeprefix(prefix)
        if token not in self.active_tokens:
            raise web.HTTPUnauthorized()
        return token

    async def _login(self, request: web.Request) -> web.Response:
        if self.login_started is not None:
            self.login_started.set()
        if self.login_gate is not None:
            await self.login_gate.wait()
        form = await request.post()
        username = str(form.get("username", ""))
        password = str(form.get("password", ""))
        self.logins.append((username, password))
        if self.login_response is not None:
            return self.login_response
        if (username, password) != ("admin", "hunter2"):
            raise web.HTTPUnauthorized()
        token = f"token-{len(self.logins)}"
        self.active_tokens.add(token)
        return web.json_response({"access_token": token, "token_type": "bearer"})

    async def _logout(self, request: web.Request) -> web.Response:
        token = self._check_auth(request)
        self.logouts.append(token)
        self.active_tokens.discard(token)
        if self.logout_status != 200:
            return web.json_response(
                {
                    "error": {
                        "code": "INTERNAL_SERVER_ERROR",
                        "message": "logout failed",
                        "detail": None,
                    }
                },
                status=self.logout_status,
            )
        return web.json_response({"detail": "logged out"})

    async def _release(self, request: web.Request) -> web.Response:
        if self.release_started is not None:
            self.release_started.set()
        if self.release_gate is not None:
            await self.release_gate.wait()
        self._check_auth(request)
        self.release_calls += 1
        return web.json_response(
            {"version": "0.1.0a1", "codename": "Raiden", "datetime_released": None}
        )

    async def _listeners(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([])

    async def _me(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        now = datetime.now(UTC).isoformat()
        return web.json_response(
            {
                "user_id": str(uuid.uuid4()),
                "username": "admin",
                "display_name": "admin",
                "role": {
                    "role_id": str(uuid.uuid4()),
                    "name": "ADMIN",
                    "description": "Administrator",
                },
                "user_account": {
                    "user_account_id": str(uuid.uuid4()),
                    "username": "admin",
                },
                "datetime_connected": now,
                "datetime_last_active": now,
            }
        )

    async def _agents(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([])


@contextlib.asynccontextmanager
async def running_server(
    fake: FakeConsortiumServer,
    sock: socket.socket | None = None,
    username: str = "admin",
    password: str = "hunter2",
    use_tls: bool = False,
) -> AsyncGenerator[ServerConfig]:
    runner = web.AppRunner(fake.build_app())
    await runner.setup()
    ssl_context = None
    if use_tls:
        ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_context.load_cert_chain(certfile=TLS_CERTIFICATE, keyfile=TLS_KEY)
    site: web.BaseSite
    if sock is None:
        site = web.TCPSite(runner, "127.0.0.1", 0, ssl_context=ssl_context)
    else:
        site = web.SockSite(runner, sock)
    await site.start()
    bound_port = int(runner.addresses[0][1])
    try:
        yield ServerConfig(
            remote_host="127.0.0.1",
            remote_port=bound_port,
            username=username,
            password=SecretStr(password),
            use_tls=use_tls,
            tls_ca_file=TLS_CERTIFICATE if use_tls else None,
        )
    finally:
        await runner.cleanup()
