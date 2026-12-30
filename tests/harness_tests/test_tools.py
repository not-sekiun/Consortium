import contextlib
import json
import socket
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web
from pydantic import SecretStr

from consortium.cli.main import run
from consortium.cli.output import EXIT_OK
from consortium.harness.config import ServerConfig
from consortium.harness.engine import Engine
from consortium.harness.permissions.policy import Mode, Permissions, Risk
from consortium.harness.permissions.review import Approve, ReviewItem
from consortium.harness.permissions.tagging import tool_policy
from consortium.harness.servers import Servers
from consortium.harness.tools.consortium_tools import build_consortium_tools
from tests.harness_tests.fakes import (
    FakeConsortiumServer,
    ScriptedModel,
    harness_config,
    running_server,
    tool_call,
    tool_calls,
)

pytestmark = pytest.mark.anyio

_NOW = datetime(2026, 12, 21, 12, 0, tzinfo=UTC).isoformat()
_AGENT_ID = str(uuid.uuid4())
_TASK_ID = str(uuid.uuid4())
_LISTENER_ID = str(uuid.uuid4())
_LISTENER_TEMPLATE_ID = str(uuid.uuid4())
_AGENT_TEMPLATE_ID = str(uuid.uuid4())
_GENERATOR_ID = str(uuid.uuid4())
_PAYLOAD_ID = str(uuid.uuid4())
_ARTIFACT_ID = str(uuid.uuid4())
_ASSET_ID = str(uuid.uuid4())
_STAGE_ID = str(uuid.uuid4())

_AGENT_TYPE = "consortium/eula/python"

_CAPABILITIES: dict[str, Any] = {
    "shell": {
        "name": "shell",
        "description": "Run a shell command.",
        "authors": ["Sekiun"],
        "requires_admin": False,
        "supported_oses": ["linux", "windows"],
        "mitre_attack_techniques": [],
        "opsec_level": {
            "level": "HIGH",
            "description": "Spawns a child process.",
            "reason": None,
        },
        "options": {},
        "channels": {},
        "validating_function": None,
    }
}

_LISTENER_TYPE = "consortium/http"

_EVENT_LOG: dict[str, Any] = {
    "current_progress": None,
    "total_count": 2,
    "entries": [
        {
            "sequence": 1,
            "event_type": "INFO",
            "message": "started",
            "data": {},
            "datetime_reported": _NOW,
        },
        {
            "sequence": 2,
            "event_type": "INFO",
            "message": "finished",
            "data": {"output": "ok"},
            "datetime_reported": _NOW,
        },
    ],
}


def _sample_agent() -> dict[str, Any]:
    return {
        "agent_id": _AGENT_ID,
        "name": "workstation-1",
        "description": "Finance laptop",
        "endpoint": "10.0.0.5:443",
        "agent_type": _AGENT_TYPE,
        "capabilities": _CAPABILITIES,
        "supported_capabilities": sorted(_CAPABILITIES.keys()),
        "user": "alice",
        "is_admin": False,
        "os": "linux",
        "version": "6.8",
        "arch": "x86_64",
        "pid": 4242,
        "locale": "en_US",
        "remote_ip": "198.51.100.10",
        "local_ip": "10.0.0.5",
        "hostname": "ws-01",
        "datetime_first_checked_in": _NOW,
        "datetime_last_checked_in": _NOW,
        "status": "ACTIVE",
        "connected_listener": {
            "listener_id": _LISTENER_ID,
            "name": "http-main",
            "listener_type": _LISTENER_TYPE,
        },
        "agent_data": {"beacon_interval": 5},
    }


def _sample_task() -> dict[str, Any]:
    return {
        "task_id": _TASK_ID,
        "agent_id": _AGENT_ID,
        "command": "shell",
        "arguments": {"command": "whoami"},
        "status": {"state": "SUCCEEDED", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "datetime_started": _NOW,
        "channels": {},
        "datetime_completed": _NOW,
    }


def _sample_listener() -> dict[str, Any]:
    return {
        "listener_id": _LISTENER_ID,
        "name": "http-main",
        "description": "Primary HTTP listener",
        "endpoint": "0.0.0.0:8080",
        "listener_type": _LISTENER_TYPE,
        "compatible_agent_templates": [],
        "parameters": {"local_host": "0.0.0.0", "local_port": 8080},
        "status": {"state": "RUNNING", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "connected_agents": [
            {
                "agent_id": _AGENT_ID,
                "name": "workstation-1",
                "agent_type": _AGENT_TYPE,
            }
        ],
        "creating_listener_template": {
            "listener_template_id": _LISTENER_TEMPLATE_ID,
            "label": "consortium.listeners.http",
            "name": "HTTP Listener",
        },
    }


def _sample_listener_template() -> dict[str, Any]:
    return {
        "listener_template_id": _LISTENER_TEMPLATE_ID,
        "label": "consortium.listeners.http",
        "name": "HTTP Listener",
        "description": "Built-in HTTP listener",
        "version": "1.0.0",
        "compatible_framework_version": ">=0.1.0a1",
        "authors": ["Sekiun"],
        "listener_type": _LISTENER_TYPE,
        "compatible_agent_templates": [],
        "options": {},
        "channels": {},
        "validating_function": None,
    }


def _sample_agent_template() -> dict[str, Any]:
    return {
        "agent_template_id": _AGENT_TEMPLATE_ID,
        "label": "consortium.agents.eula.python",
        "name": "EULA Python Agent",
        "description": "Built-in Python agent",
        "version": "1.0.0",
        "compatible_framework_version": ">=0.1.0a1",
        "authors": ["Sekiun"],
        "agent_type": _AGENT_TYPE,
        "compatible_listener_types": ["consortium/http"],
        "options": {},
        "channels": {},
        "validating_function": None,
    }


def _sample_generator() -> dict[str, Any]:
    return {
        "agent_generator_id": _GENERATOR_ID,
        "name": "eula-gen-1",
        "description": "Python payload build",
        "agent_type": _AGENT_TYPE,
        "compatible_listener_types": ["consortium/http"],
        "parameters": {"callback_host": "10.0.0.1"},
        "status": {"state": "COMPLETED", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "agent_generator_build_steps": [
            {
                "name": "render",
                "description": "Render template",
                "datetime_started": _NOW,
                "datetime_stopped": _NOW,
                "time_elapsed_in_seconds": 0.2,
                "status": {"state": "COMPLETED", "error": None},
            }
        ],
        "creating_agent_template": {
            "agent_template_id": _AGENT_TEMPLATE_ID,
            "label": "consortium.agents.eula.python",
            "name": "EULA Python Agent",
        },
    }


def _sample_payload() -> dict[str, Any]:
    return {
        "resource_id": _PAYLOAD_ID,
        "name": "agent.py",
        "description": "Generated Python agent",
        "size": 4096,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": "d41d8cd98f00b204e9800998ecf8427e",
        "is_directory": False,
        "data": {
            "agent_template": {
                "label": "consortium.agents.eula.python",
                "name": "EULA Python Agent",
            },
            "agent_type": "consortium/eula/python",
            "build_parameters": {"callback_host": "10.0.0.1"},
            "payload_data": {},
            "resolved_agent_template": None,
        },
    }


def _sample_artifact() -> dict[str, Any]:
    return {
        "resource_id": _ARTIFACT_ID,
        "name": "etc-hosts.txt",
        "description": "Downloaded hosts file",
        "size": 512,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": "0cc175b9c0f1b6a831c399e269772661",
        "is_directory": False,
        "data": {
            "agent": {
                "agent_id": _AGENT_ID,
                "name": "workstation-1",
                "agent_type": "consortium/eula/python",
            },
            "resolved_agent": None,
        },
    }


def _sample_asset() -> dict[str, Any]:
    return {
        "resource_id": _ASSET_ID,
        "name": "tool.bin",
        "description": "Helper binary",
        "size": 1024,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": "92eb5ffee6ae2fec3ad71c777531578f",
        "is_directory": False,
        "data": {
            "user_account": {
                "user_account_id": "0e9d8c7b-6a59-4483-b726-15f4e3d2c1b0",
                "username": "admin",
                "role": "ADMIN",
            },
            "resolved_user_account": None,
        },
    }


def _sample_stage() -> dict[str, Any]:
    return {
        "stage_id": _STAGE_ID,
        "key": "win-x64",
        "name": "primary-stage",
        "description": "Primary payload stage",
        "source_type": "PAYLOAD",
        "resource_id": _PAYLOAD_ID,
        "allowed_listener_ids": [_LISTENER_ID],
        "max_downloads": 5,
        "download_count": 1,
        "enabled": True,
        "status": "ACTIVE",
        "datetime_created": _NOW,
        "datetime_last_served": _NOW,
        "stage_data": {"campaign": "red"},
    }


class _ReadOnlyConsortiumServer(FakeConsortiumServer):
    """Fake loopback server implementing every read-only REST endpoint used by tools."""

    def __init__(self) -> None:
        super().__init__()
        self.recorded_queries: dict[str, dict[str, str]] = {}

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.router.add_get("/api/agents/{agent_id}", self._agent_by_id)
        app.router.add_get("/api/tasks", self._tasks)
        app.router.add_get("/api/tasks/{task_id}", self._task_by_id)
        app.router.add_get("/api/listeners/{listener_id}", self._listener_by_id)
        app.router.add_get("/api/listener-templates", self._listener_templates)
        app.router.add_get(
            "/api/listener-templates/{listener_template_id}",
            self._listener_template_by_id,
        )
        app.router.add_get("/api/agent-templates", self._agent_templates)
        app.router.add_get(
            "/api/agent-templates/{agent_template_id}", self._agent_template_by_id
        )
        app.router.add_get("/api/agent-generators", self._generators)
        app.router.add_get(
            "/api/agent-generators/{agent_generator_id}", self._generator_by_id
        )
        app.router.add_get("/api/payloads", self._payloads)
        app.router.add_get("/api/artifacts", self._artifacts)
        app.router.add_get("/api/assets", self._assets)
        app.router.add_get("/api/stages", self._stages)
        app.router.add_get("/api/stages/{stage_id}", self._stage_by_id)
        return app

    async def _agents(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_agent()])

    async def _agent_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        if request.match_info["agent_id"] != _AGENT_ID:
            return web.json_response(
                {
                    "error": {
                        "code": "AGENT_NOT_FOUND_ERROR",
                        "message": "Agent not found.",
                        "detail": None,
                    }
                },
                status=404,
            )
        return web.json_response(_sample_agent())

    async def _tasks(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.recorded_queries["tasks"] = dict(request.query)
        return web.json_response([_sample_task()])

    async def _task_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.recorded_queries["task"] = dict(request.query)
        return web.json_response(_sample_task())

    async def _listeners(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_listener()])

    async def _listener_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.recorded_queries["listener"] = dict(request.query)
        return web.json_response(_sample_listener())

    async def _listener_templates(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_listener_template()])

    async def _listener_template_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_listener_template())

    async def _agent_templates(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_agent_template()])

    async def _agent_template_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_agent_template())

    async def _generators(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_generator()])

    async def _generator_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.recorded_queries["generator"] = dict(request.query)
        return web.json_response(_sample_generator())

    async def _payloads(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_payload()])

    async def _artifacts(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_artifact()])

    async def _assets(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_asset()])

    async def _stages(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_stage()])

    async def _stage_by_id(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_stage())


@contextlib.asynccontextmanager
async def _connected(server: ServerConfig) -> AsyncGenerator[Servers]:
    """Servers with this one connected, named `lab`."""
    servers = Servers(configs={"lab": server})
    servers.open(name="lab")
    try:
        yield servers
    finally:
        assert await servers.close() == []


async def test_every_read_only_tool_is_tagged_safe() -> None:
    expected_safe = {
        "find",
        "list_servers",
        "disconnect_server",
        "get_server_info",
        "get_server_config",
        "list_agents",
        "get_agent",
        "list_tasks",
        "get_task",
        "wait_for_task",
        "list_listeners",
        "get_listener",
        "list_listener_templates",
        "get_listener_template",
        "list_agent_templates",
        "get_agent_template",
        "list_agent_generators",
        "get_agent_generator",
        "list_resources",
        "get_resource",
        "list_stages",
        "get_stage",
    }
    expected_risky = {
        "update_agent",
        "delete_agent",
        "task_agent",
        "delete_task",
        "create_listener",
        "update_listener",
        "delete_listener",
        "manage_listener",
        "create_agent_generator",
        "update_agent_generator",
        "delete_agent_generator",
        "manage_agent_generator",
        "update_resource",
        "delete_resource",
        "create_stage",
        "update_stage",
        "delete_stage",
    }
    valid_args: dict[str, Any] = {
        "server": "lab",
        "agent_id": _AGENT_ID,
        "task_id": _TASK_ID,
        "command": "whoami",
        "listener_id": _LISTENER_ID,
        "listener_template_id": _LISTENER_TEMPLATE_ID,
        "agent_template_id": _AGENT_TEMPLATE_ID,
        "agent_generator_id": _GENERATOR_ID,
        "resource": "payload",
        "resource_id": _PAYLOAD_ID,
        "stage_id": _STAGE_ID,
        "source_type": "PAYLOAD",
        "action": "start",
    }
    fake = _ReadOnlyConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            tools = build_consortium_tools(servers=servers)
            policy = tool_policy(tools)
            by_name = {tool.name: tool for tool in tools}
            assert set(by_name) == expected_safe | expected_risky | {"connect_server"}
            for name in expected_safe:
                assert policy.classify(name, valid_args).risk is Risk.SAFE
            for name in expected_risky:
                assert policy.classify(name, valid_args).risk is Risk.RISKY


async def test_read_only_tools_return_expected_summaries_and_details() -> None:
    fake = _ReadOnlyConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            info = json.loads(
                await by_name["get_server_info"].ainvoke({"server": "lab"})
            )
            assert info["release"]["version"] == "0.1.0a1"
            assert info["user"]["username"] == "admin"
            assert info["user"]["role"] == "ADMIN"

            agents = json.loads(await by_name["list_agents"].ainvoke({"server": "lab"}))
            assert len(agents) == 1
            assert agents[0]["agent_id"] == _AGENT_ID
            assert agents[0]["agent_type"] == "consortium/eula/python"
            assert "agent_data" not in agents[0]

            agent = json.loads(
                await by_name["get_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID}
                )
            )
            assert agent["agent_id"] == _AGENT_ID
            assert agent["agent_data"] == {"beacon_interval": 5}
            assert "shell" in agent["capabilities"]

            tasks = json.loads(
                await by_name["list_tasks"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID, "status": "SUCCEEDED"}
                )
            )
            assert fake.recorded_queries["tasks"] == {
                "agent_id": _AGENT_ID,
                "status": "SUCCEEDED",
            }
            assert tasks[0]["task_id"] == _TASK_ID
            assert tasks[0]["event_log_entries_count"] == 2
            assert "event_log" not in tasks[0]

            task = json.loads(
                await by_name["get_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "limit": 5, "offset": 1}
                )
            )
            assert fake.recorded_queries["task"] == {"limit": "5", "offset": "1"}
            assert len(task["event_log"]["entries"]) == 2

            listeners = json.loads(
                await by_name["list_listeners"].ainvoke({"server": "lab"})
            )
            assert listeners[0]["listener_id"] == _LISTENER_ID
            assert listeners[0]["connected_agents_count"] == 1
            assert "parameters" not in listeners[0]

            listener = json.loads(
                await by_name["get_listener"].ainvoke(
                    {
                        "server": "lab",
                        "listener_id": _LISTENER_ID,
                        "limit": 10,
                        "offset": 0,
                    }
                )
            )
            assert fake.recorded_queries["listener"] == {"limit": "10", "offset": "0"}
            assert listener["parameters"]["local_port"] == 8080

            l_templates = json.loads(
                await by_name["list_listener_templates"].ainvoke({"server": "lab"})
            )
            assert l_templates[0]["listener_template_id"] == _LISTENER_TEMPLATE_ID
            assert "options" not in l_templates[0]

            l_template = json.loads(
                await by_name["get_listener_template"].ainvoke(
                    {"server": "lab", "listener_template_id": _LISTENER_TEMPLATE_ID}
                )
            )
            assert l_template["label"] == "consortium.listeners.http"
            assert "options" in l_template

            a_templates = json.loads(
                await by_name["list_agent_templates"].ainvoke({"server": "lab"})
            )
            assert a_templates[0]["agent_template_id"] == _AGENT_TEMPLATE_ID
            assert a_templates[0]["compatible_listener_types"] == ["consortium/http"]

            a_template = json.loads(
                await by_name["get_agent_template"].ainvoke(
                    {"server": "lab", "agent_template_id": _AGENT_TEMPLATE_ID}
                )
            )
            assert a_template["agent_type"] == "consortium/eula/python"

            generators = json.loads(
                await by_name["list_agent_generators"].ainvoke({"server": "lab"})
            )
            assert generators[0]["agent_generator_id"] == _GENERATOR_ID
            assert "agent_generator_build_steps" not in generators[0]

            generator = json.loads(
                await by_name["get_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "limit": 3,
                        "offset": 0,
                    }
                )
            )
            assert fake.recorded_queries["generator"] == {"limit": "3", "offset": "0"}
            assert generator["agent_generator_build_steps"][0]["name"] == "render"

            payloads = json.loads(
                await by_name["list_resources"].ainvoke(
                    {"server": "lab", "resource": "payload"}
                )
            )
            assert payloads[0]["resource_id"] == _PAYLOAD_ID
            assert payloads[0]["agent_template"]["name"] == "EULA Python Agent"

            artifacts = json.loads(
                await by_name["list_resources"].ainvoke(
                    {"server": "lab", "resource": "artifact"}
                )
            )
            assert artifacts[0]["resource_id"] == _ARTIFACT_ID
            assert artifacts[0]["agent"]["agent_id"] == _AGENT_ID

            assets = json.loads(
                await by_name["list_resources"].ainvoke(
                    {"server": "lab", "resource": "asset"}
                )
            )
            assert assets[0]["resource_id"] == _ASSET_ID
            assert assets[0]["user_account"]["username"] == "admin"

            stages = json.loads(await by_name["list_stages"].ainvoke({"server": "lab"}))
            assert stages[0]["stage_id"] == _STAGE_ID
            assert stages[0]["key"] == "win-x64"
            assert "stage_data" not in stages[0]

            stage = json.loads(
                await by_name["get_stage"].ainvoke(
                    {"server": "lab", "stage_id": _STAGE_ID}
                )
            )
            assert stage["stage_id"] == _STAGE_ID
            assert stage["stage_data"] == {"campaign": "red"}

            # Every call reused the same ServerSession login.
            assert len(fake.logins) == 1


# Filters its lists by `id_prefix` and `search`, as the real server does.
class _SearchableConsortiumServer(_ReadOnlyConsortiumServer):
    def __init__(self) -> None:
        super().__init__()
        self.whole_lists: list[str] = []

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.middlewares.append(self._filter)
        return app

    @web.middleware
    async def _filter(self, request: web.Request, handler: Any) -> web.StreamResponse:
        response = await handler(request)
        items = json.loads(response.text) if response.status == 200 else None
        if not isinstance(items, list):
            return response
        if not request.query:
            self.whole_lists.append(request.path)
        prefix = request.query.get("id_prefix", "").lower()
        text = request.query.get("search", "").lower()
        id_fields = {
            "/api/agents": "agent_id",
            "/api/listeners": "listener_id",
            "/api/agent-generators": "agent_generator_id",
            "/api/agent-templates": "agent_template_id",
            "/api/listener-templates": "listener_template_id",
            "/api/tasks": "task_id",
            "/api/stages": "stage_id",
        }
        id_field = id_fields.get(request.path, "resource_id")
        fields = ("label", "name", "description", "hostname", "key")
        return web.json_response(
            [
                item
                for item in items
                if item[id_field].startswith(prefix)
                and any(text in str(item.get(f) or "").lower() for f in fields)
            ]
        )


async def test_find_says_what_a_name_or_an_id_refers_to_on_every_server() -> None:
    async with (
        running_server(fake=_SearchableConsortiumServer()) as lab,
        running_server(fake=_SearchableConsortiumServer()) as field,
    ):
        servers = Servers(configs={"lab": lab, "field": field})
        servers.open(name="lab")
        servers.open(name="field")
        try:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            async def find(identifier: str) -> dict[str, Any]:
                return json.loads(
                    await by_name["find"].ainvoke({"identifier": identifier})
                )

            for identifier in ("WS-01", "workstation-1", _AGENT_ID, _AGENT_ID[:13]):
                found = (await find(identifier))["found"]
                assert {(f["server"], f["kind"], f["agent_id"]) for f in found} == {
                    ("lab", "agent", _AGENT_ID),
                    ("field", "agent", _AGENT_ID),
                }
            for identifier, kind in (
                (_TASK_ID, "task"),
                (_LISTENER_ID, "listener"),
                (_LISTENER_TEMPLATE_ID, "listener template"),
                (_AGENT_TEMPLATE_ID, "agent template"),
                (_GENERATOR_ID, "agent generator"),
                (_STAGE_ID, "stage"),
                (_PAYLOAD_ID, "payload"),
                (_ARTIFACT_ID, "artifact"),
                (_ASSET_ID, "asset"),
            ):
                found = (await find(identifier))["found"]
                assert {f["kind"] for f in found} == {kind}

            # A similar name is offered as another thing, never as the answer.
            missing = await find("ws-02")
            assert missing["found"] == []
            assert missing["all_agent_hostnames"] == ["ws-01"]
            assert missing["similar_but_different"][0]["hostname"] == "ws-01"
            assert "could_not_search" not in missing
        finally:
            await servers.close()


async def test_find_only_downloads_whole_lists_to_suggest_similar_names() -> None:
    fake = _SearchableConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            for identifier in ("ws-01", _TASK_ID[:8]):
                await by_name["find"].ainvoke({"identifier": identifier})
            assert fake.whole_lists == []

            await by_name["find"].ainvoke({"identifier": "ws-02"})
            assert "/api/agents" in fake.whole_lists
            # Tasks have no name to suggest.
            assert "/api/tasks" not in fake.whole_lists


async def test_find_only_takes_a_whole_name_and_names_a_thing_once() -> None:
    fake = _SearchableConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            async def find(identifier: str) -> list[dict[str, Any]]:
                answer = await by_name["find"].ainvoke({"identifier": identifier})
                return json.loads(answer)["found"]

            # Part of a hostname, and a word of the agent's description.
            assert await find("ws-0") == []
            assert await find("Finance") == []

            # A name that is also the start of the same thing's ID.
            sample_agent = {**_sample_agent(), "hostname": _AGENT_ID[:8]}
            with patch(f"{__name__}._sample_agent", return_value=sample_agent):
                assert len(await find(_AGENT_ID[:8])) == 1


async def test_find_does_not_call_a_name_missing_when_a_search_failed() -> None:
    # This server only lists agents and listeners; every other request is a 404.
    async with running_server(fake=FakeConsortiumServer()) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            result = json.loads(await by_name["find"].ainvoke({"identifier": "ws-99"}))
    assert result["found"] == []
    assert "stages on lab" in result["could_not_search"]
    assert "does not exist" not in result["message"]


async def test_engine_runs_read_only_tools_and_respects_permission_modes() -> None:
    fake = _ReadOnlyConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            # Default ask_risky runs safe read-only tools without prompting.
            model = ScriptedModel.replying(
                tool_calls(
                    ("get_server_info", {"server": "lab"}),
                    ("list_agents", {"server": "lab"}),
                ),
                "Found workstation-1.",
            )
            with (
                patch(
                    "consortium.harness.engine.load_config",
                    return_value=harness_config(),
                ),
                patch("consortium.harness.engine.load_model", return_value=model),
            ):
                engine = Engine(config_path="config.yaml", servers=servers)

            asked: list[ReviewItem] = []

            async def reviewer(item: ReviewItem) -> Approve:
                asked.append(item)
                return Approve()

            reply = await engine.arun("What agents are connected?", reviewer=reviewer)
            assert reply == "Found workstation-1."
            assert asked == []
            assert len(fake.logins) == 1

            # In ask_all mode, even SAFE read-only tools pause for review.
            ask_all_model = ScriptedModel.replying(
                tool_call("list_listeners", {"server": "lab"}), "One listener."
            )
            with (
                patch(
                    "consortium.harness.engine.load_config",
                    return_value=harness_config(),
                ),
                patch(
                    "consortium.harness.engine.load_model", return_value=ask_all_model
                ),
            ):
                ask_all_engine = Engine(
                    config_path="config.yaml",
                    permissions=Permissions(Mode.ASK_ALL),
                    servers=servers,
                )

            assert (
                await ask_all_engine.arun("List listeners.", reviewer=reviewer)
                == "One listener."
            )
            assert [item.tool for item in asked] == ["list_listeners"]


async def test_engine_without_server_session_loads_no_tools() -> None:
    model = ScriptedModel.replying("Hello.")
    with (
        patch("consortium.harness.engine.load_config", return_value=harness_config()),
        patch("consortium.harness.engine.load_model", return_value=model),
    ):
        engine = Engine(config_path="config.yaml", servers=None)
    assert engine.tools == []


async def test_api_operation_error_returns_structured_json_without_crashing() -> None:
    fake = _ReadOnlyConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            missing_id = str(uuid.uuid4())
            model = ScriptedModel.replying(
                tool_call("get_agent", {"server": "lab", "agent_id": missing_id}),
                "That agent does not exist.",
            )
            with (
                patch(
                    "consortium.harness.engine.load_config",
                    return_value=harness_config(),
                ),
                patch("consortium.harness.engine.load_model", return_value=model),
            ):
                engine = Engine(config_path="config.yaml", servers=servers)

            async def approve(item: ReviewItem) -> Approve:
                return Approve()

            reply = await engine.arun("Inspect missing-id.", reviewer=approve)
            assert reply == "That agent does not exist."
            tool_messages = [m for m in engine.history if m.type == "tool"]
            payload = json.loads(tool_messages[0].text)
            assert payload["error"]["status_code"] == 404
            assert payload["error"]["code"] == "AGENT_NOT_FOUND_ERROR"


async def test_transport_and_auth_errors_never_leak_password() -> None:
    fake = _ReadOnlyConsortiumServer()
    async with running_server(fake=fake, password="super-secret-password") as server:
        async with _connected(server=server) as servers:
            list_agents = {t.name: t for t in build_consortium_tools(servers=servers)}[
                "list_agents"
            ]
            raw = await list_agents.ainvoke({"server": "lab"})
            assert "super-secret-password" not in raw
            assert "error" in json.loads(raw)

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    unreachable = ServerConfig(
        remote_host="127.0.0.1",
        remote_port=sock.getsockname()[1],
        username="admin",
        password=SecretStr("unreachable-secret"),
    )
    try:
        async with _connected(server=unreachable) as servers:
            list_agents = {t.name: t for t in build_consortium_tools(servers=servers)}[
                "list_agents"
            ]
            raw = await list_agents.ainvoke({"server": "lab"})
            assert "unreachable-secret" not in raw
            assert "error" in json.loads(raw)
    finally:
        sock.close()


def test_cli_one_shot_prompt_uses_server_tools_and_logs_out(
    tmp_path: Path, capsys
) -> None:
    import asyncio

    fake = _ReadOnlyConsortiumServer()
    model = ScriptedModel.replying(
        tool_call("list_agents", {"server": "lab"}),
        "Connected: workstation-1.",
    )

    async def _run_with_server() -> int:
        async with running_server(fake=fake) as server:
            config_file = tmp_path / "harness.yaml"
            config_file.write_text(
                "llm:\n"
                "  provider: ollama\n"
                "  model: fake\n"
                "servers:\n"
                "  lab:\n"
                f"    remote_host: {server.remote_host}\n"
                f"    remote_port: {server.remote_port}\n"
                f"    username: {server.username}\n"
                f"    password: {server.password.get_secret_value()}\n"
                "permissions:\n"
                "  audit_log: null\n",
                encoding="utf-8",
            )
            # Run the CLI entry point in a worker thread so asyncio.run() inside
            # _run_once gets its own event loop while the loopback server runs here.
            with patch("consortium.harness.engine.load_model", return_value=model):
                return await asyncio.to_thread(
                    run,
                    argv=["harness", "-c", str(config_file), "-p", "List agents."],
                )

    exit_code = asyncio.run(_run_with_server())
    assert exit_code == EXIT_OK
    assert capsys.readouterr().out == "Connected: workstation-1.\n"
    assert len(fake.logins) == 1
    assert len(fake.logouts) == 1
