import asyncio
import json
from unittest.mock import patch

import pytest
from aiohttp import web

from consortium.harness import servers as servers_module
from consortium.harness.engine import Engine
from consortium.harness.exceptions import ServerNotConnectedError, ServerRequestError
from consortium.harness.permissions.policy import Risk
from consortium.harness.permissions.review import (
    Approve,
    ReviewItem,
    reject_all,
)
from consortium.harness.servers import Servers, parse_address
from tests.harness_tests.fakes import (
    FakeConsortiumServer,
    ScriptedModel,
    harness_config,
    running_server,
    tool_call,
)

pytestmark = pytest.mark.anyio


async def test_several_servers_are_connected_at_once_and_closed_together():
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = Servers(configs={"lab": first, "prod": second})
        await servers.connect(name="lab")
        await servers.connect(name="prod")
        await servers.connect(name="prod")  # already connected
        assert servers.connected == ["lab", "prod"]

        await servers.disconnect(name="lab")
        assert servers.connected == ["prod"]
        with pytest.raises(ServerNotConnectedError, match="Connected: prod"):
            servers.session(name="lab")

        await servers.connect(name="lab")
        assert await servers.close() == []

    assert (len(lab.logins), len(prod.logins)) == (2, 1)
    assert lab.logouts == ["token-1", "token-2"]
    assert prod.logouts == ["token-1"]


async def test_a_server_opened_at_startup_is_connected_once_it_has_logged_in():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        servers = Servers(configs={"lab": server})
        servers.open(name="lab")
        assert servers.connected == []
        await servers.connect(name="lab")
        assert servers.connected == ["lab"]
        assert await servers.close() == []

    assert len(fake.logins) == 1


async def test_a_failed_login_leaves_the_server_disconnected():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake, password="wrong-password") as server:
        servers = Servers(configs={"lab": server})
        with pytest.raises(ServerRequestError, match="Could not connect") as raised:
            await servers.connect(name="lab")
        with pytest.raises(ServerRequestError):
            await servers.add(config=server)

    assert "wrong-password" not in str(raised.value)
    assert servers.connected == []
    assert list(servers.configs) == ["lab"]


async def test_the_password_does_not_follow_a_redirect_or_come_back_in_an_error():
    lab, other = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as server, running_server(fake=other) as second:
        servers = Servers(configs={"lab": server})
        lab.login_response = web.Response(
            status=307,
            headers={"Location": f"http://127.0.0.1:{second.remote_port}/api/login"},
        )
        with pytest.raises(ServerRequestError):
            await servers.connect(name="lab")
        assert other.logins == []

        error = {"code": "BAD", "message": "got hunter2", "detail": "hunter2"}
        lab.login_response = web.json_response({"error": error}, status=500)
        with pytest.raises(ServerRequestError, match="HTTP 500") as raised:
            await servers.connect(name="lab")
        assert "hunter2" not in str(raised.value)


async def test_an_added_server_can_be_reconnected_by_name_but_not_replaced():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        servers = Servers(configs={})
        name = await servers.add(config=server)
        # With the account, so an approval for it does not cover another account.
        assert name == f"admin@127.0.0.1:{server.remote_port}"
        with pytest.raises(ServerRequestError, match="Already connected"):
            await servers.add(config=server)
        await servers.disconnect(name=name)
        await servers.connect(name=name)
        assert await servers.close() == []


async def test_a_server_with_tls_is_connected_to_and_named_apart_from_one_without():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake, use_tls=True) as server:
        servers = Servers(configs={})
        name = await servers.add(config=server)
        assert name == f"https://admin@127.0.0.1:{server.remote_port}"
        assert await servers.close() == []

    assert len(fake.logins) == 1


async def test_a_busy_server_stays_connected_when_disconnecting_times_out(monkeypatch):
    monkeypatch.setattr(servers_module, "_LOGOUT_TIMEOUT_SECONDS", 0.05)
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        servers = Servers(configs={"lab": server})
        await servers.connect(name="lab")
        async with servers.session(name="lab").rest_api():
            with pytest.raises(ServerRequestError, match="Still connected"):
                await servers.disconnect(name="lab")
        assert servers.connected == ["lab"]
        assert await servers.close() == []


async def test_a_server_that_does_not_answer_the_login_times_out(monkeypatch):
    monkeypatch.setattr(servers_module, "_LOGIN_TIMEOUT_SECONDS", 0.05)
    fake = FakeConsortiumServer()
    fake.login_gate = asyncio.Event()
    async with running_server(fake=fake) as server:
        servers = Servers(configs={"lab": server})
        with pytest.raises(ServerRequestError, match="did not answer in time"):
            await servers.connect(name="lab")
        fake.login_gate.set()

    assert servers.connected == []


@pytest.mark.parametrize(
    ("address", "parsed"),
    [
        ("admin@10.0.0.5:8443", ("admin", "10.0.0.5", 8443, False)),
        ("admin@c2.example", ("admin", "c2.example", 9999, False)),
        ("https://admin@c2.example:443", ("admin", "c2.example", 443, True)),
        ("admin@[::1]:8443", ("admin", "[::1]", 8443, False)),
    ],
)
def test_addresses_are_read(address, parsed):
    assert parse_address(address=address) == parsed


@pytest.mark.parametrize(
    "address",
    [
        "admin@",
        "@host",
        "admin@host:port",
        "admin@host:0",
        "admin@host:99999",
        "admin@host/path",
        "http://admin@host",
        "https://host",
    ],
)
def test_malformed_addresses_are_refused(address):
    with pytest.raises(ServerRequestError, match="user@host:port"):
        parse_address(address=address)


def test_an_address_with_a_password_is_refused_without_repeating_it():
    with pytest.raises(ServerRequestError, match="Leave the password out") as raised:
        parse_address(address="admin:hunter2@host")
    assert "hunter2" not in str(raised.value)


# The agent's side: what it is asked about, and what it is told.


def _engine(servers: Servers, *calls, **permissions) -> Engine:
    model = ScriptedModel.replying(
        *(turn for call in calls for turn in (tool_call(*call), "Done."))
    )
    config = harness_config(**permissions)
    with (
        patch("consortium.harness.engine.load_config", return_value=config),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        return Engine(config_path="config.yaml", servers=servers)


def _results(engine: Engine) -> list[str]:
    return [message.text for message in engine.history if message.type == "tool"]


async def test_the_agent_asks_to_connect_and_an_approval_covers_only_that_server():
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    asked: list[ReviewItem] = []

    async def reviewer(item: ReviewItem) -> Approve:
        asked.append(item)
        return Approve(for_session=True)

    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = Servers(configs={"lab": first, "prod": second})
        engine = _engine(
            servers,
            ("connect_server", {"server": "lab"}),
            ("disconnect_server", {"server": "lab"}),
            ("connect_server", {"server": "lab"}),
            ("connect_server", {"server": "prod"}),
        )
        for _ in range(4):
            await engine.arun("Go on.", reviewer=reviewer)
        assert servers.connected == ["lab", "prod"]
        assert await servers.close() == []

    assert [item.args for item in asked] == [{"server": "lab"}, {"server": "prod"}]
    assert f"127.0.0.1:{first.remote_port} as 'admin'" in asked[0].classification.reason


async def test_the_agent_sees_names_but_no_addresses_or_logins():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        servers = Servers(configs={"lab": server, "prod": server})
        # It logs in with the first request, so the agent need not ask to connect.
        servers.open(name="lab")
        engine = _engine(servers, ("list_servers", {}))
        await engine.arun("Which servers?", reviewer=reject_all)

    assert json.loads(_results(engine)[0]) == [
        {"name": "lab", "connected": True},
        {"name": "prod", "connected": False},
    ]


async def test_an_unknown_server_is_refused_without_asking():
    async def reviewer(item: ReviewItem):
        raise AssertionError("Nothing to approve.")

    engine = _engine(
        Servers(configs={}), ("connect_server", {"server": "admin@evil.example"})
    )
    await engine.arun("Connect.", reviewer=reviewer)

    assert "There is no server with that name." in _results(engine)[0]


async def test_reading_from_a_server_that_is_not_connected_does_not_connect_to_it():
    fake = FakeConsortiumServer()
    async with running_server(fake=fake) as server:
        engine = _engine(
            Servers(configs={"lab": server}), ("list_agents", {"server": "lab"})
        )
        await engine.arun("List agents.", reviewer=reject_all)

    assert "Not connected to a server named 'lab'" in _results(engine)[0]
    assert fake.logins == []


async def test_a_rule_can_let_the_agent_connect_to_one_server_without_asking():
    lab, prod = FakeConsortiumServer(), FakeConsortiumServer()
    async with running_server(fake=lab) as first, running_server(fake=prod) as second:
        servers = Servers(configs={"lab": first, "prod": second})
        engine = _engine(
            servers,
            ("connect_server", {"server": "lab"}),
            ("connect_server", {"server": "prod"}),
            rules=[
                {
                    "tool": "connect_server",
                    "when": {"server": {"eq": "lab"}},
                    "risk": Risk.SAFE,
                }
            ],
        )
        for _ in range(2):
            await engine.arun("Go on.", reviewer=reject_all)
        assert servers.connected == ["lab"]
        assert await servers.close() == []

    assert prod.logins == []
