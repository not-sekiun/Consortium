import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import threading
import time
import uuid
import zipfile
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from aiohttp import web

from consortium.api.exceptions import InvalidRestAPIPathParameterError, RestAPIError
from consortium.api.rest import RestAPI
from consortium.harness import session as harness_session
from consortium.harness.config import PermissionRule, ServerConfig
from consortium.harness.engine import Engine
from consortium.harness.permissions.audit import AuditLog
from consortium.harness.permissions.policy import (
    Classification,
    Mode,
    Permissions,
    Risk,
)
from consortium.harness.permissions.review import Approve, ReviewItem
from consortium.harness.permissions.rules import compile_rules
from consortium.harness.permissions.tagging import tool_policy
from consortium.harness.servers import Servers
from consortium.harness.tools import _agent_tools, _repository_tools, file_tools
from consortium.harness.tools.consortium_tools import build_consortium_tools
from consortium.harness.tools.file_tools import Workspace
from tests.harness_tests.fakes import (
    FakeConsortiumServer,
    ScriptedModel,
    running_server,
    tool_calls,
)

pytestmark = pytest.mark.anyio

_NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC).isoformat()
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

_LISTENER_TYPE = "consortium/http"

_EVENT_LOG: dict[str, Any] = {
    "current_progress": None,
    "total_count": 0,
    "entries": [],
}


def _sample_server_config() -> dict[str, Any]:
    return {
        "local_host": "127.0.0.1",
        "local_port": 9999,
        "remote_host_whitelist": [],
        "remote_host_blacklist": [],
        "server_header": "Consortium",
        "ssl_keyfile": None,
        "ssl_certfile": None,
        "database": "sqlite:///consortium.db",
    }


def _sample_agent(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "agent_id": _AGENT_ID,
        "name": "workstation-1",
        "description": "Finance laptop",
        "endpoint": "10.0.0.5:443",
        "agent_type": _AGENT_TYPE,
        "capabilities": {},
        "supported_capabilities": [],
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
        "connected_listener": None,
        "agent_data": {},
    }
    base.update(overrides)
    return base


def _sample_listener(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "listener_id": _LISTENER_ID,
        "name": "http-main",
        "description": "Primary HTTP listener",
        "endpoint": "0.0.0.0:8080",
        "listener_type": _LISTENER_TYPE,
        "compatible_agent_templates": [],
        "parameters": {"local_host": "0.0.0.0", "local_port": 8080},
        "status": {"state": "INITIALIZED", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "connected_agents": [],
        "creating_listener_template": {
            "listener_template_id": _LISTENER_TEMPLATE_ID,
            "label": "consortium.listeners.http",
            "name": "HTTP Listener",
        },
    }
    base.update(overrides)
    return base


def _sample_generator(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "agent_generator_id": _GENERATOR_ID,
        "name": "eula-gen-1",
        "description": "Python payload build",
        "agent_type": _AGENT_TYPE,
        "compatible_listener_types": ["consortium/http"],
        "parameters": {"callback_host": "10.0.0.1"},
        "status": {"state": "INITIALIZED", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "agent_generator_build_steps": [],
        "creating_agent_template": {
            "agent_template_id": _AGENT_TEMPLATE_ID,
            "label": "consortium.agents.eula.python",
            "name": "EULA Python Agent",
        },
    }
    base.update(overrides)
    return base


def _sample_payload(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "resource_id": _PAYLOAD_ID,
        "name": "agent.py",
        "description": "Generated Python agent",
        "size": 12,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": hashlib.md5(b"payload-body").hexdigest(),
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
    base.update(overrides)
    return base


def _sample_artifact(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "resource_id": _ARTIFACT_ID,
        "name": "hosts.txt",
        "description": "Downloaded hosts file",
        "size": 13,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": hashlib.md5(b"artifact-body").hexdigest(),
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
    base.update(overrides)
    return base


def _sample_asset(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "resource_id": _ASSET_ID,
        "name": "tool.bin",
        "description": "Helper binary",
        "size": 10,
        "exists_on_disk": True,
        "datetime_created": _NOW,
        "datetime_modified": _NOW,
        "md5_checksum": hashlib.md5(b"asset-body").hexdigest(),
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
    base.update(overrides)
    return base


def _sample_task(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "task_id": _TASK_ID,
        "agent_id": _AGENT_ID,
        "command": "shell",
        "arguments": {"command": "whoami"},
        "status": {"state": "QUEUED", "error": None},
        "event_log": _EVENT_LOG,
        "datetime_created": _NOW,
        "datetime_started": None,
        "channels": {},
        "datetime_completed": None,
    }
    base.update(overrides)
    return base


def _sample_stage(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "stage_id": _STAGE_ID,
        "key": "win-x64",
        "name": "primary-stage",
        "description": "Primary stage",
        "source_type": "PAYLOAD",
        "resource_id": _PAYLOAD_ID,
        "allowed_listener_ids": [_LISTENER_ID],
        "max_downloads": 5,
        "download_count": 0,
        "enabled": True,
        "status": "ACTIVE",
        "datetime_created": _NOW,
        "datetime_last_served": None,
        "stage_data": {},
    }
    base.update(overrides)
    return base


class _FullConsortiumServer(FakeConsortiumServer):
    """Fake loopback server covering all harness-exposed REST endpoints."""

    def __init__(self) -> None:
        super().__init__()
        self.calls: list[tuple[str, str, Any]] = []
        self.downloads: dict[str, bytes] = {
            f"payload:{_PAYLOAD_ID}": b"payload-body",
            f"artifact:{_ARTIFACT_ID}": b"artifact-body",
            f"asset:{_ASSET_ID}": b"asset-body",
        }
        self.uploaded_assets: list[dict[str, Any]] = []
        self.task_responses: list[dict[str, Any] | tuple[int, dict[str, Any]]] = []
        self.task_queries: list[dict[str, str]] = []
        self.delete_task_error: tuple[int, dict[str, Any]] | None = None
        self.task_agent_error: tuple[int, dict[str, Any]] | None = None

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.router.add_get("/api/server/config", self._server_config)

        # Listeners
        app.router.add_post("/api/listeners", self._create_listener)
        app.router.add_patch("/api/listeners/{listener_id}", self._update_listener)
        app.router.add_delete("/api/listeners/{listener_id}", self._delete_listener)
        app.router.add_post("/api/listeners/{listener_id}/start", self._start_listener)
        app.router.add_post("/api/listeners/{listener_id}/stop", self._stop_listener)
        app.router.add_post(
            "/api/listeners/{listener_id}/cancel", self._cancel_listener
        )

        # Agent generators
        app.router.add_post("/api/agent-generators", self._create_generator)
        app.router.add_patch(
            "/api/agent-generators/{agent_generator_id}", self._update_generator
        )
        app.router.add_delete(
            "/api/agent-generators/{agent_generator_id}", self._delete_generator
        )
        app.router.add_post(
            "/api/agent-generators/{agent_generator_id}/start", self._start_generator
        )
        app.router.add_post(
            "/api/agent-generators/{agent_generator_id}/stop", self._stop_generator
        )
        app.router.add_post(
            "/api/agent-generators/{agent_generator_id}/cancel", self._cancel_generator
        )

        # Agents and tasks
        app.router.add_post("/api/agents/{agent_id}/tasks", self._task_agent)
        app.router.add_patch("/api/agents/{agent_id}", self._update_agent)
        app.router.add_delete("/api/agents/{agent_id}", self._delete_agent)
        app.router.add_get("/api/tasks/{task_id}", self._get_task)
        app.router.add_delete("/api/tasks/{task_id}", self._delete_task)

        # Repository: payloads, artifacts, assets
        app.router.add_get("/api/payloads/{resource_id}/download", self._dl_payload)
        app.router.add_get("/api/payloads/{resource_id}", self._get_payload)
        app.router.add_patch("/api/payloads/{resource_id}", self._update_payload)
        app.router.add_delete("/api/payloads/{resource_id}", self._delete_payload)

        app.router.add_get("/api/artifacts/{resource_id}/download", self._dl_artifact)
        app.router.add_get("/api/artifacts/{resource_id}", self._get_artifact)
        app.router.add_patch("/api/artifacts/{resource_id}", self._update_artifact)
        app.router.add_delete("/api/artifacts/{resource_id}", self._delete_artifact)

        app.router.add_post("/api/assets", self._upload_asset)
        app.router.add_get("/api/assets/{resource_id}/download", self._dl_asset)
        app.router.add_get("/api/assets/{resource_id}", self._get_asset)
        app.router.add_patch("/api/assets/{resource_id}", self._update_asset)
        app.router.add_delete("/api/assets/{resource_id}", self._delete_asset)

        # Stages
        app.router.add_post("/api/stages", self._create_stage)
        app.router.add_get("/api/stages", self._list_stages)
        app.router.add_get("/api/stages/{stage_id}", self._get_stage)
        app.router.add_patch("/api/stages/{stage_id}", self._update_stage)
        app.router.add_delete("/api/stages/{stage_id}", self._delete_stage)
        return app

    async def _server_config(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_server_config())

    async def _create_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        return web.json_response(
            _sample_listener(
                name=body.get("name") or "auto-listener",
                description=body.get("description", ""),
                parameters=body.get("options", {}),
            )
        )

    async def _update_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_listener(**body))

    async def _delete_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _start_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.json_response(
            _sample_listener(status={"state": "STARTED", "error": None}), status=202
        )

    async def _stop_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.json_response(
            _sample_listener(status={"state": "STOPPED", "error": None}), status=202
        )

    async def _cancel_listener(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.json_response(
            _sample_listener(status={"state": "CANCELLED", "error": None}), status=202
        )

    async def _create_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        return web.json_response(
            _sample_generator(
                name=body.get("name") or "auto-gen",
                description=body.get("description", ""),
                parameters=body.get("options", {}),
            )
        )

    async def _update_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_generator(**body))

    async def _delete_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _start_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.Response(status=202)

    async def _stop_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.Response(status=202)

    async def _cancel_generator(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("POST", request.path, None))
        return web.Response(status=202)

    async def _task_agent(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        if self.task_agent_error is not None:
            status, payload = self.task_agent_error
            return web.json_response(payload, status=status)
        return web.json_response(
            _sample_task(
                agent_id=request.match_info["agent_id"],
                command=body["command"],
                arguments=body.get("arguments", {}),
            )
        )

    async def _get_task(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.task_queries.append(dict(request.query))
        self.calls.append(("GET", request.path, dict(request.query)))
        if self.task_responses:
            nxt = (
                self.task_responses.pop(0)
                if len(self.task_responses) > 1
                else self.task_responses[0]
            )
            if isinstance(nxt, tuple):
                status, payload = nxt
                return web.json_response(payload, status=status)
            return web.json_response(nxt)
        return web.json_response(_sample_task())

    async def _delete_task(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        if self.delete_task_error is not None:
            status, payload = self.delete_task_error
            return web.json_response(payload, status=status)
        return web.Response(status=204)

    async def _update_agent(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_agent(**body))

    async def _delete_agent(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _get_payload(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_payload())

    async def _update_payload(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_payload(**body))

    async def _delete_payload(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _get_artifact(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_artifact())

    async def _update_artifact(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_artifact(**body))

    async def _delete_artifact(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _get_asset(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_asset())

    async def _update_asset(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        return web.json_response(_sample_asset(**body))

    async def _delete_asset(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _create_stage(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("POST", request.path, body))
        return web.json_response(
            _sample_stage(
                source_type=body["source_type"],
                resource_id=body["resource_id"],
                key=body.get("key"),
                name=body.get("name") or "auto-stage",
                description=body.get("description", ""),
                allowed_listener_ids=body.get("allowed_listener_ids"),
                max_downloads=body.get("max_downloads"),
                enabled=body.get("enabled", True),
                status="ACTIVE" if body.get("enabled", True) else "DISABLED",
                stage_data=body.get("stage_data") or {},
            ),
            status=201,
        )

    async def _list_stages(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response([_sample_stage()])

    async def _get_stage(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        return web.json_response(_sample_stage())

    async def _update_stage(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        body = await request.json()
        self.calls.append(("PATCH", request.path, body))
        overrides = {k: v for k, v in body.items() if k != "reset_download_count"}
        if body.get("reset_download_count"):
            overrides["download_count"] = 0
        if "enabled" in body:
            overrides["status"] = "ACTIVE" if body["enabled"] else "DISABLED"
        return web.json_response(_sample_stage(**overrides))

    async def _delete_stage(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        self.calls.append(("DELETE", request.path, None))
        return web.Response(status=204)

    async def _serve_download(self, kind: str, request: web.Request) -> web.Response:
        self._check_auth(request)
        rid = request.match_info["resource_id"]
        key = f"{kind}:{rid}"
        if key not in self.downloads:
            return web.json_response(
                {
                    "error": {
                        "code": "RESOURCE_NOT_FOUND_ERROR",
                        "message": "Resource not found.",
                        "detail": None,
                    }
                },
                status=404,
            )
        return web.Response(body=self.downloads[key])

    async def _dl_payload(self, request: web.Request) -> web.Response:
        return await self._serve_download("payload", request)

    async def _dl_artifact(self, request: web.Request) -> web.Response:
        return await self._serve_download("artifact", request)

    async def _dl_asset(self, request: web.Request) -> web.Response:
        return await self._serve_download("asset", request)

    async def _upload_asset(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        reader = await request.multipart()
        fields: dict[str, Any] = {}
        file_bytes = b""
        filename: str | None = None
        async for part in reader:
            if part.name == "file":
                filename = part.filename
                file_bytes = await part.read()
            elif part.name is not None:
                fields[part.name] = await part.text()
        record = {
            "filename": filename,
            "content": file_bytes,
            "fields": fields,
        }
        self.uploaded_assets.append(record)
        is_dir = fields.get("is_directory") == "true"
        asset_name = fields.get("name") or filename or "uploaded"
        return web.json_response(
            _sample_asset(
                name=asset_name,
                description=fields.get("description", ""),
                size=len(file_bytes),
                md5_checksum=hashlib.md5(file_bytes).hexdigest(),
                is_directory=is_dir,
            )
        )


@contextlib.asynccontextmanager
async def _connected(server: ServerConfig) -> AsyncGenerator[Servers]:
    servers = Servers(configs={"lab": server})
    servers.open(name="lab")
    try:
        yield servers
    finally:
        assert await servers.close() == []


def _link_folder(link: Path, target: Path) -> None:
    if os.name == "nt":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


async def test_server_config_listener_generator_agent_and_repo_crud_tools() -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            # IAM, transfer (no workspace), and old split names excluded.
            for omitted in (
                "list_users",
                "create_user_account",
                "list_roles",
                "download_resource",
                "upload_asset",
                "start_listener",
                "stop_listener",
                "cancel_listener",
                "start_agent_generator",
                "stop_agent_generator",
                "cancel_agent_generator",
                "list_payloads",
                "get_payload",
                "delete_asset",
                "download_payload",
            ):
                assert omitted not in by_name

            # Server config
            cfg = json.loads(
                await by_name["get_server_config"].ainvoke({"server": "lab"})
            )
            assert cfg["local_port"] == 9999
            assert cfg["database"] == "sqlite:///consortium.db"

            # Listeners CRUD & lifecycle
            created_l = json.loads(
                await by_name["create_listener"].ainvoke(
                    {
                        "server": "lab",
                        "listener_template_id": _LISTENER_TEMPLATE_ID,
                        "options": {"local_port": 8443},
                        "name": "https-edge",
                        "description": "Edge",
                    }
                )
            )
            assert created_l["name"] == "https-edge"
            assert created_l["parameters"] == {"local_port": 8443}
            assert fake.calls[-1] == (
                "POST",
                "/api/listeners",
                {
                    "listener_template_id": _LISTENER_TEMPLATE_ID,
                    "options": {"local_port": 8443},
                    "name": "https-edge",
                    "description": "Edge",
                },
            )

            updated_l = json.loads(
                await by_name["update_listener"].ainvoke(
                    {
                        "server": "lab",
                        "listener_id": _LISTENER_ID,
                        "name": "renamed-listener",
                    }
                )
            )
            assert updated_l["name"] == "renamed-listener"
            assert fake.calls[-1] == (
                "PATCH",
                f"/api/listeners/{_LISTENER_ID}",
                {"name": "renamed-listener"},
            )

            started_l = json.loads(
                await by_name["manage_listener"].ainvoke(
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "start"}
                )
            )
            assert started_l["status"]["state"] == "STARTED"

            stopped_l = json.loads(
                await by_name["manage_listener"].ainvoke(
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "stop"}
                )
            )
            assert stopped_l["status"]["state"] == "STOPPED"

            cancelled_l = json.loads(
                await by_name["manage_listener"].ainvoke(
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "cancel"}
                )
            )
            assert cancelled_l["status"]["state"] == "CANCELLED"

            deleted_l = json.loads(
                await by_name["delete_listener"].ainvoke(
                    {"server": "lab", "listener_id": _LISTENER_ID}
                )
            )
            assert deleted_l == {"deleted": True, "listener_id": _LISTENER_ID}

            # Generators CRUD & lifecycle
            created_g = json.loads(
                await by_name["create_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_template_id": _AGENT_TEMPLATE_ID,
                        "options": {"callback_host": "10.0.0.2"},
                        "name": "gen-2",
                    }
                )
            )
            assert created_g["name"] == "gen-2"
            assert fake.calls[-1] == (
                "POST",
                "/api/agent-generators",
                {
                    "agent_template_id": _AGENT_TEMPLATE_ID,
                    "options": {"callback_host": "10.0.0.2"},
                    "name": "gen-2",
                    "description": "",
                },
            )

            updated_g = json.loads(
                await by_name["update_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "parameters": {"callback_host": "10.0.0.3"},
                    }
                )
            )
            assert updated_g["parameters"] == {"callback_host": "10.0.0.3"}

            assert json.loads(
                await by_name["manage_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "start",
                    }
                )
            ) == {"start_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["manage_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "stop",
                    }
                )
            ) == {"stop_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["manage_agent_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "cancel",
                    }
                )
            ) == {"cancel_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["delete_agent_generator"].ainvoke(
                    {"server": "lab", "agent_generator_id": _GENERATOR_ID}
                )
            ) == {"deleted": True, "agent_generator_id": _GENERATOR_ID}

            # Agents update & delete
            updated_a = json.loads(
                await by_name["update_agent"].ainvoke(
                    {
                        "server": "lab",
                        "agent_id": _AGENT_ID,
                        "description": "Updated host",
                    }
                )
            )
            assert updated_a["description"] == "Updated host"
            assert json.loads(
                await by_name["delete_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID}
                )
            ) == {"deleted": True, "agent_id": _AGENT_ID}

            # Repository get / update / delete
            for kind, rid in (
                ("payload", _PAYLOAD_ID),
                ("artifact", _ARTIFACT_ID),
                ("asset", _ASSET_ID),
            ):
                fetched = json.loads(
                    await by_name["get_resource"].ainvoke(
                        {"server": "lab", "resource": kind, "resource_id": rid}
                    )
                )
                assert fetched["resource_id"] == rid

                updated = json.loads(
                    await by_name["update_resource"].ainvoke(
                        {
                            "server": "lab",
                            "resource": kind,
                            "resource_id": rid,
                            "name": f"renamed-{kind}",
                        }
                    )
                )
                assert updated["name"] == f"renamed-{kind}"

                deleted = json.loads(
                    await by_name["delete_resource"].ainvoke(
                        {"server": "lab", "resource": kind, "resource_id": rid}
                    )
                )
                assert deleted == {
                    "deleted": True,
                    "resource": kind,
                    "resource_id": rid,
                }


async def test_empty_update_calls_return_error_without_hitting_server() -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            for name, args in (
                ("update_listener", {"server": "lab", "listener_id": _LISTENER_ID}),
                (
                    "update_agent_generator",
                    {"server": "lab", "agent_generator_id": _GENERATOR_ID},
                ),
                ("update_agent", {"server": "lab", "agent_id": _AGENT_ID}),
                (
                    "update_resource",
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                    },
                ),
                (
                    "update_resource",
                    {
                        "server": "lab",
                        "resource": "artifact",
                        "resource_id": _ARTIFACT_ID,
                    },
                ),
                (
                    "update_resource",
                    {"server": "lab", "resource": "asset", "resource_id": _ASSET_ID},
                ),
            ):
                result = json.loads(await by_name[name].ainvoke(args))
                assert "error" in result
            assert fake.calls == []
            assert fake.logins == []


async def test_download_and_upload_tools_stream_files_and_pack_directories(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    logs_dir = ws_root / "logs"
    logs_dir.mkdir()
    (logs_dir / "audit.jsonl").write_text("{}\n", encoding="utf-8")
    workspace = Workspace(root=ws_root, protected=[tmp_path / "harness.yaml", logs_dir])

    fake = _FullConsortiumServer()
    empty_id = str(uuid.uuid4())
    fake.downloads[f"payload:{empty_id}"] = b""

    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }

            # Download payload, artifact, asset into nested workspace folders
            for kind, rid, expected in (
                ("payload", _PAYLOAD_ID, b"payload-body"),
                ("artifact", _ARTIFACT_ID, b"artifact-body"),
                ("asset", _ASSET_ID, b"asset-body"),
            ):
                dest = f"downloads/{kind}.bin"
                res = json.loads(
                    await by_name["download_resource"].ainvoke(
                        {
                            "server": "lab",
                            "resource": kind,
                            "resource_id": rid,
                            "path": dest,
                        }
                    )
                )
                assert res == {
                    "resource": kind,
                    "resource_id": rid,
                    "path": dest,
                    "bytes_written": len(expected),
                    "md5_checksum": hashlib.md5(expected).hexdigest(),
                }
                assert (ws_root / dest).read_bytes() == expected

            # Empty (0-byte) download succeeds cleanly
            empty_res = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": empty_id,
                        "path": "empty.bin",
                    }
                )
            )
            assert empty_res["bytes_written"] == 0
            assert (ws_root / "empty.bin").read_bytes() == b""

            # 404 download leaves existing file untouched and creates no new folders
            existing = ws_root / "keep.bin"
            existing.write_bytes(b"original")
            missing_id = str(uuid.uuid4())
            err_existing = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "asset",
                        "resource_id": missing_id,
                        "path": "keep.bin",
                    }
                )
            )
            assert err_existing["error"]["status_code"] == 404
            assert existing.read_bytes() == b"original"

            err_new_dir = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "asset",
                        "resource_id": missing_id,
                        "path": "never_created/file.bin",
                    }
                )
            )
            assert err_new_dir["error"]["status_code"] == 404
            assert not (ws_root / "never_created").exists()
            assert list(ws_root.rglob("*.partial")) == []

            # Upload regular file
            local_file = ws_root / "helper.sh"
            local_file.write_bytes(b"#!/bin/sh\necho hi\n")
            uploaded = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {
                        "server": "lab",
                        "path": "helper.sh",
                        "description": "Shell helper",
                    }
                )
            )
            assert uploaded["name"] == "helper.sh"
            assert uploaded["is_directory"] is False
            assert fake.uploaded_assets[-1]["content"] == b"#!/bin/sh\necho hi\n"
            assert fake.uploaded_assets[-1]["fields"]["is_directory"] == "false"

            # Upload archive file with is_directory=True
            archive_file = ws_root / "bundle.tar.gz"
            archive_file.write_bytes(b"fake-tar-gz")
            uploaded_archive = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {
                        "server": "lab",
                        "path": "bundle.tar.gz",
                        "is_directory": True,
                        "archive_format": ".tar.gz",
                        "name": "bundle",
                    }
                )
            )
            assert uploaded_archive["name"] == "bundle"
            assert uploaded_archive["is_directory"] is True
            assert (
                fake.uploaded_assets[-1]["fields"]["directory_archive_file_format"]
                == ".tar.gz"
            )

            # Upload local directory -> auto-packed as ZIP, skipping .git dirs/files and junctions
            kit = ws_root / "kit"
            (kit / "sub").mkdir(parents=True)
            (kit / "empty_sub").mkdir()
            (kit / "a.txt").write_text("alpha", encoding="utf-8")
            # Pre-1980 timestamp (1970-01-01) must pack cleanly without ValueError.
            os.utime(kit / "a.txt", (0, 0))
            (kit / "sub" / "b.txt").write_text("beta", encoding="utf-8")
            (kit / "sub" / ".git").write_text(
                "gitdir: ../.git/worktrees/x", encoding="utf-8"
            )
            (kit / ".git").mkdir()
            (kit / ".git" / "config").write_text("secret-git", encoding="utf-8")
            outside = tmp_path / "outside"
            outside.mkdir()
            (outside / "leak.txt").write_text("do-not-upload", encoding="utf-8")
            _link_folder(kit / "linked_out", outside)

            uploaded_dir = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "kit", "description": "Operator kit"}
                )
            )
            assert uploaded_dir["name"] == "kit"
            assert uploaded_dir["is_directory"] is True
            assert set(uploaded_dir["skipped_entries"]) == {
                ".git/",
                "linked_out/",
                "sub/.git",
            }
            assert (
                fake.uploaded_assets[-1]["fields"]["directory_archive_file_format"]
                == ".zip"
            )
            with zipfile.ZipFile(
                io.BytesIO(fake.uploaded_assets[-1]["content"]), "r"
            ) as zf:
                names = set(zf.namelist())
                assert "a.txt" in names
                assert "sub/b.txt" in names
                assert any(n.rstrip("/") == "empty_sub" for n in names)
                assert not any(".git" in n for n in names)
                assert not any("leak.txt" in n for n in names)

            # archive_format with is_directory=False returns an error instead of being ignored
            ignored_fmt = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {
                        "server": "lab",
                        "path": "helper.sh",
                        "is_directory": False,
                        "archive_format": ".zip",
                    }
                )
            )
            assert "error" in ignored_fmt
            assert "is_directory" in ignored_fmt["error"]["message"]

            # Directory containing a potential secret file is refused
            secret_dir = ws_root / "with_secret"
            secret_dir.mkdir()
            (secret_dir / ".env").write_text("API_KEY=123", encoding="utf-8")
            secret_err = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "with_secret"}
                )
            )
            assert "error" in secret_err
            assert "potential secret file" in secret_err["error"]["message"]

            # Missing upload path, bad archive_format on directory, and downloading over a directory
            missing_up = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "does_not_exist.bin"}
                )
            )
            assert "error" in missing_up

            bad_fmt_up = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {
                        "server": "lab",
                        "path": "kit",
                        "archive_format": ".tar.gz",
                    }
                )
            )
            assert "error" in bad_fmt_up

            dl_over_dir = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "kit",
                    }
                )
            )
            assert "error" in dl_over_dir
            assert (ws_root / "kit").is_dir()


async def test_transfer_tools_enforce_workspace_classification_and_rules(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    logs_dir = ws_root / "logs"
    logs_dir.mkdir()
    config_file = tmp_path / "harness.yaml"
    config_file.write_text("llm: {provider: ollama, model: fake}\n", encoding="utf-8")
    (ws_root / "notes.txt").write_text("hi", encoding="utf-8")
    (ws_root / ".env").write_text("SECRET=1", encoding="utf-8")
    (ws_root / "downloads").mkdir()
    (ws_root / "other").mkdir()
    _link_folder(ws_root / "downloads" / "escape", ws_root / "other")

    other_outside = tmp_path / "outside.txt"
    other_outside.write_text("x", encoding="utf-8")
    os.link(other_outside, ws_root / "hardlinked.txt")
    os.link(config_file, ws_root / "linked_config.txt")

    workspace = Workspace(root=ws_root, protected=[config_file, logs_dir])
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            tools = build_consortium_tools(servers=servers, workspace=workspace)
            policy = tool_policy(tools)

            # Downloads
            for kind in ("payload", "artifact", "asset"):
                dl_cls = policy.classify(
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": kind,
                        "resource_id": _PAYLOAD_ID,
                        "path": "a.bin",
                    },
                )
                assert dl_cls.risk is Risk.RISKY
                assert f"downloads {kind}" in dl_cls.reason
                for bad_path in (
                    "../out.bin",
                    "logs/audit.jsonl",
                    ".git/hooks/post-checkout",
                    "hardlinked.txt",
                    "downloads/escape/a.bin",
                ):
                    assert (
                        policy.classify(
                            "download_resource",
                            {
                                "server": "lab",
                                "resource": kind,
                                "resource_id": _PAYLOAD_ID,
                                "path": bad_path,
                            },
                        ).risk
                        is Risk.FORBIDDEN
                    )

            # Uploads
            normal_up = policy.classify(
                "upload_asset", {"server": "lab", "path": "notes.txt"}
            )
            assert normal_up.risk is Risk.RISKY
            secret_up = policy.classify(
                "upload_asset", {"server": "lab", "path": ".env"}
            )
            assert secret_up.risk is Risk.RISKY
            assert "secrets" in secret_up.reason
            (ws_root / "pkg.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
            archive_up = policy.classify(
                "upload_asset", {"server": "lab", "path": "pkg.zip"}
            )
            assert archive_up.risk is Risk.RISKY
            assert (
                "Archive contents are not inspected for secrets." in archive_up.reason
            )
            for bad_path in (
                "../harness.yaml",
                "logs/audit.jsonl",
                "linked_config.txt",
                ".git/config",
                "downloads/escape/file.txt",
            ):
                assert (
                    policy.classify(
                        "upload_asset", {"server": "lab", "path": bad_path}
                    ).risk
                    is Risk.FORBIDDEN
                )

            # A permission rule marking downloads/** safe cannot be carried via a link
            rule = PermissionRule.model_validate(
                {
                    "tool": "download_resource",
                    "when": {
                        "resource": {"eq": "payload"},
                        "path": {"glob": "downloads/**"},
                    },
                    "risk": "safe",
                }
            )
            ruled_policy = tool_policy(tools, compile_rules([rule], tools))
            assert (
                ruled_policy.classify(
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "downloads/ok.bin",
                    },
                ).risk
                is Risk.SAFE
            )
            assert (
                ruled_policy.classify(
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "asset",
                        "resource_id": _ASSET_ID,
                        "path": "downloads/ok.bin",
                    },
                ).risk
                is Risk.RISKY
            )
            assert (
                ruled_policy.classify(
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "downloads/escape/bad.bin",
                    },
                ).risk
                is Risk.FORBIDDEN
            )


async def test_engine_wires_workspace_into_consortium_tools_and_enforces_review(
    tmp_path: Path,
) -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        config_file = tmp_path / "harness.yaml"
        config_file.write_text(
            "llm:\n"
            "  provider: ollama\n"
            "  model: fake\n"
            "permissions:\n"
            "  mode: ask_risky\n"
            "  audit_log: null\n"
            "workspace:\n"
            f"  root: '{tmp_path / 'ws'}'\n",
            encoding="utf-8",
        )
        model = ScriptedModel.replying(
            tool_calls(
                ("get_server_config", {"server": "lab"}),
                (
                    "manage_listener",
                    {
                        "server": "lab",
                        "listener_id": _LISTENER_ID,
                        "action": "start",
                    },
                ),
                (
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "../escape.bin",
                    },
                ),
            ),
            "Done.",
        )
        async with _connected(server=server) as servers:
            with patch("consortium.harness.engine.load_model", return_value=model):
                engine = Engine(
                    config_path=config_file,
                    permissions=Permissions(Mode.ASK_RISKY),
                    servers=servers,
                )

            tool_names = {t.name for t in engine.tools}
            assert {
                "download_resource",
                "upload_asset",
                "task_agent",
                "wait_for_task",
                "delete_task",
                "manage_shell_job",
                "list_stages",
                "create_stage",
            } <= tool_names
            assert len(engine.tools) == 49

            reviewed: list[str] = []

            async def approve(item: ReviewItem) -> Approve:
                reviewed.append(item.tool)
                return Approve()

            reply = await engine.arun("Run checks.", reviewer=approve)
            assert reply == "Done."
            # SAFE get_server_config ran without review, RISKY manage_listener asked,
            # FORBIDDEN download_resource was refused without review or disk write.
            assert reviewed == ["manage_listener"]
            assert not (tmp_path / "escape.bin").exists()
            tool_messages = [m for m in engine.history if m.type == "tool"]
            by_tool = {m.name: m for m in tool_messages}
            assert by_tool["get_server_config"].status == "success"
            assert by_tool["manage_listener"].status == "success"
            assert by_tool["download_resource"].status == "error"
            assert "refused" in by_tool["download_resource"].text


@pytest.mark.parametrize(
    "bad_id",
    [
        "../user-accounts/00000000-0000-0000-0000-000000000000",
        "../../user-accounts",
        "../tasks/123",
        "../logout/user-account/victim#",
        "foo?bar=1",
        "not-a-uuid",
        "..",
        "",
    ],
)
async def test_crafted_ids_are_forbidden_even_under_safe_rules(
    tmp_path: Path, bad_id: str
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace = Workspace(root=ws_root, protected=[])
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            tools = build_consortium_tools(servers=servers, workspace=workspace)
            broad_safe = PermissionRule.model_validate(
                {"tool": "*", "when": {"server": {"eq": "lab"}}, "risk": "safe"}
            )
            policy = tool_policy(tools, compile_rules([broad_safe], tools))

            id_calls = [
                ("get_agent", {"server": "lab", "agent_id": bad_id}),
                ("update_agent", {"server": "lab", "agent_id": bad_id, "name": "x"}),
                ("delete_agent", {"server": "lab", "agent_id": bad_id}),
                (
                    "task_agent",
                    {"server": "lab", "agent_id": bad_id, "command": "whoami"},
                ),
                ("list_tasks", {"server": "lab", "agent_id": bad_id}),
                ("get_task", {"server": "lab", "task_id": bad_id}),
                ("wait_for_task", {"server": "lab", "task_id": bad_id}),
                ("delete_task", {"server": "lab", "task_id": bad_id}),
                ("get_listener", {"server": "lab", "listener_id": bad_id}),
                (
                    "get_listener_template",
                    {"server": "lab", "listener_template_id": bad_id},
                ),
                (
                    "create_listener",
                    {"server": "lab", "listener_template_id": bad_id},
                ),
                ("update_listener", {"server": "lab", "listener_id": bad_id}),
                ("delete_listener", {"server": "lab", "listener_id": bad_id}),
                (
                    "manage_listener",
                    {"server": "lab", "listener_id": bad_id, "action": "start"},
                ),
                ("get_agent_template", {"server": "lab", "agent_template_id": bad_id}),
                (
                    "create_agent_generator",
                    {"server": "lab", "agent_template_id": bad_id},
                ),
                (
                    "get_agent_generator",
                    {"server": "lab", "agent_generator_id": bad_id},
                ),
                (
                    "update_agent_generator",
                    {"server": "lab", "agent_generator_id": bad_id},
                ),
                (
                    "delete_agent_generator",
                    {"server": "lab", "agent_generator_id": bad_id},
                ),
                (
                    "manage_agent_generator",
                    {"server": "lab", "agent_generator_id": bad_id, "action": "start"},
                ),
                (
                    "get_resource",
                    {"server": "lab", "resource": "payload", "resource_id": bad_id},
                ),
                (
                    "update_resource",
                    {"server": "lab", "resource": "artifact", "resource_id": bad_id},
                ),
                (
                    "delete_resource",
                    {"server": "lab", "resource": "asset", "resource_id": bad_id},
                ),
                (
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": bad_id,
                        "path": "x.bin",
                    },
                ),
            ]
            for tool_name, args in id_calls:
                assert policy.classify(tool_name, args).risk is Risk.FORBIDDEN, (
                    tool_name
                )

            # Direct calls also reject traversal characters as defense in depth.
            by_name = {t.name: t for t in tools}
            direct = json.loads(
                await by_name["delete_resource"].ainvoke(
                    {"server": "lab", "resource": "payload", "resource_id": bad_id}
                )
            )
            assert "error" in direct
            assert fake.calls == []


async def test_consolidated_discriminators_emit_precise_reasons_and_forbid_invalid_values(
    tmp_path: Path,
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace = Workspace(root=ws_root, protected=[])
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            tools = build_consortium_tools(servers=servers, workspace=workspace)
            broad_safe = PermissionRule.model_validate(
                {"tool": "*", "when": {"server": {"eq": "lab"}}, "risk": "safe"}
            )
            plain_policy = tool_policy(tools)
            safe_policy = tool_policy(tools, compile_rules([broad_safe], tools))

            # Descriptive approval messages per action and resource
            assert (
                "starts listener"
                in plain_policy.classify(
                    "manage_listener",
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "start"},
                ).reason
            )
            assert (
                "gracefully stops listener"
                in plain_policy.classify(
                    "manage_listener",
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "stop"},
                ).reason
            )
            assert (
                "immediately aborts agent generator"
                in plain_policy.classify(
                    "manage_agent_generator",
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "cancel",
                    },
                ).reason
            )
            assert (
                "permanently deletes asset"
                in plain_policy.classify(
                    "delete_resource",
                    {"server": "lab", "resource": "asset", "resource_id": _ASSET_ID},
                ).reason
            )

            # Uppercase UUIDs are also forbidden so callers cannot evade exact-match
            # permission rules by changing hex case.
            protect_listener = PermissionRule.model_validate(
                {
                    "tool": "delete_listener",
                    "when": {"listener_id": {"eq": _LISTENER_ID}},
                    "risk": "forbidden",
                }
            )
            allow_all_lab = PermissionRule.model_validate(
                {"tool": "*", "when": {"server": {"eq": "lab"}}, "risk": "safe"}
            )
            case_policy = tool_policy(
                tools, compile_rules([protect_listener, allow_all_lab], tools)
            )
            assert (
                case_policy.classify(
                    "delete_listener",
                    {"server": "lab", "listener_id": _LISTENER_ID},
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                case_policy.classify(
                    "delete_listener",
                    {"server": "lab", "listener_id": _LISTENER_ID.upper()},
                ).risk
                is Risk.FORBIDDEN
            )

            # Invalid action or resource discriminators are FORBIDDEN even under safe rules
            for tool_name, bad_args in (
                (
                    "manage_listener",
                    {"server": "lab", "listener_id": _LISTENER_ID, "action": "restart"},
                ),
                (
                    "manage_agent_generator",
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "kill",
                    },
                ),
                ("list_resources", {"server": "lab", "resource": "user"}),
                (
                    "get_resource",
                    {"server": "lab", "resource": "role", "resource_id": _ASSET_ID},
                ),
                (
                    "update_resource",
                    {"server": "lab", "resource": "role", "resource_id": _ASSET_ID},
                ),
                (
                    "delete_resource",
                    {"server": "lab", "resource": "role", "resource_id": _ASSET_ID},
                ),
                (
                    "download_resource",
                    {
                        "server": "lab",
                        "resource": "role",
                        "resource_id": _ASSET_ID,
                        "path": "x.bin",
                    },
                ),
            ):
                assert safe_policy.classify(tool_name, bad_args).risk is Risk.FORBIDDEN


async def test_rest_api_rejects_path_traversal_segments_and_accepts_uuid_objects() -> (
    None
):
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with RestAPI(
            username=server.username,
            password=server.password.get_secret_value(),
            remote_host=server.remote_host,
            remote_port=server.remote_port,
        ) as api:
            for bad in (
                "../user-accounts/victim",
                "a/b",
                "a\\b",
                "x#frag",
                "x?q=1",
                "x%2fy",
                "..",
                ".",
                "",
            ):
                with pytest.raises(
                    InvalidRestAPIPathParameterError, match="single path segment"
                ) as exc_info:
                    await api.delete_payload(bad)
                assert isinstance(exc_info.value, RestAPIError)
                assert isinstance(exc_info.value, ValueError)
                with pytest.raises(
                    InvalidRestAPIPathParameterError, match="single path segment"
                ):
                    api.download_payload(bad)
            assert fake.calls == []

            # Passing a UUID object (such as model.resource_id) continues to work.
            payload = await api.get_payload(uuid.UUID(_PAYLOAD_ID))  # type: ignore[arg-type]
            assert str(payload.resource_id) == _PAYLOAD_ID


async def test_mid_stream_drop_and_size_limit_preserve_existing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace = Workspace(root=ws_root, protected=[])

    class _CleanDroppingServer(FakeConsortiumServer):
        def build_app(self) -> web.Application:
            app = super().build_app()
            app.router.add_get("/api/payloads/{resource_id}/download", self._dl)
            return app

        async def _dl(self, request: web.Request) -> web.StreamResponse:
            self._check_auth(request)
            rid = request.match_info["resource_id"]
            if rid == _PAYLOAD_ID:
                resp = web.StreamResponse(
                    status=200, headers={"Content-Length": "1000"}
                )
                await resp.prepare(request)
                await resp.write(b"partial-data")
                assert request.transport is not None
                request.transport.close()
                return resp
            return web.Response(body=b"x" * 200)

    fake = _CleanDroppingServer()
    oversize_id = str(uuid.uuid4())
    target = ws_root / "sub" / "existing.bin"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"intact")

    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }
            drop_res = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "sub/existing.bin",
                    }
                )
            )
            assert "error" in drop_res
            assert target.read_bytes() == b"intact"
            assert list(ws_root.rglob("*.partial")) == []

            monkeypatch.setattr(_repository_tools, "_MAX_DOWNLOAD_BYTES", 50)
            limit_res = json.loads(
                await by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": oversize_id,
                        "path": "sub/existing.bin",
                    }
                )
            )
            assert "error" in limit_res
            assert "limit" in limit_res["error"]["message"]
            assert target.read_bytes() == b"intact"
            assert list(ws_root.rglob("*.partial")) == []


async def test_download_detects_link_swap_mid_transfer(tmp_path: Path) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    out_dir = ws_root / "out"
    out_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = Workspace(root=ws_root, protected=[])

    chunk_sent = asyncio.Event()
    resume_stream = asyncio.Event()

    class _SlowDownloadServer(FakeConsortiumServer):
        def build_app(self) -> web.Application:
            app = super().build_app()
            app.router.add_get("/api/payloads/{resource_id}/download", self._dl)
            return app

        async def _dl(self, request: web.Request) -> web.StreamResponse:
            self._check_auth(request)
            resp = web.StreamResponse(status=200)
            await resp.prepare(request)
            await resp.write(b"first-chunk")
            chunk_sent.set()
            await resume_stream.wait()
            await resp.write(b"second-chunk")
            await resp.write_eof()
            return resp

    fake = _SlowDownloadServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }
            dl_task = asyncio.create_task(
                by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "out/file.bin",
                    }
                )
            )
            await chunk_sent.wait()
            # Swap a sibling folder via a link? Remove empty `out` once partial exists
            # isn't possible while open on Windows, so swap `out/sub` before first chunk
            # or swap `out` when empty: test before-first-chunk swap cleanly.
            resume_stream.set()
            res = json.loads(await dl_task)
            assert res["bytes_written"] == len(b"first-chunksecond-chunk")

    # Now test a swap that happens BEFORE the first chunk arrives (while waiting on network).
    before_first_chunk = asyncio.Event()
    proceed = asyncio.Event()
    swap_dir = ws_root / "swap_dir"
    swap_dir.mkdir()

    class _DelayedFirstChunkServer(FakeConsortiumServer):
        def build_app(self) -> web.Application:
            app = super().build_app()
            app.router.add_get("/api/payloads/{resource_id}/download", self._dl)
            return app

        async def _dl(self, request: web.Request) -> web.StreamResponse:
            self._check_auth(request)
            before_first_chunk.set()
            await proceed.wait()
            return web.Response(body=b"secret-payload")

    async with running_server(fake=_DelayedFirstChunkServer()) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }
            dl_task = asyncio.create_task(
                by_name["download_resource"].ainvoke(
                    {
                        "server": "lab",
                        "resource": "payload",
                        "resource_id": _PAYLOAD_ID,
                        "path": "swap_dir/escaped.bin",
                    }
                )
            )
            await before_first_chunk.wait()
            swap_dir.rmdir()
            _link_folder(swap_dir, outside)
            proceed.set()
            result = json.loads(await dl_task)
            assert "error" in result
            assert not (outside / "escaped.bin").exists()


async def test_cancelling_directory_pack_propagates_cancelled_error_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    folder = ws_root / "big"
    folder.mkdir()
    (folder / "a.txt").write_text("hi", encoding="utf-8")
    workspace = Workspace(root=ws_root, protected=[])

    entered = asyncio.Event()
    loop = asyncio.get_running_loop()

    def slow_pack(
        self: Workspace,
        directory: str,
        archive_path: Path,
        *,
        cancel: threading.Event | None = None,
    ) -> list[str]:
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("partial.txt", "data")
            loop.call_soon_threadsafe(entered.set)
            assert cancel is not None
            cancel.wait(timeout=10)
            # Keep the archive open briefly after cancellation is signalled: without
            # waiting for this thread, TemporaryDirectory cleanup fails with
            # PermissionError on Windows.
            time.sleep(0.15)
        return []

    monkeypatch.setattr(Workspace, "pack_directory", slow_pack)
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }
            task = asyncio.create_task(
                by_name["upload_asset"].ainvoke({"server": "lab", "path": "big"})
            )
            await entered.wait()
            # Two rapid cancellations (as from repeated Ctrl-C) must still wait for
            # the thread to close the ZIP before cleaning up the temp folder.
            task.cancel()
            await asyncio.sleep(0.02)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


async def test_single_file_upload_limit_hardlink_skip_and_skipped_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_root = tmp_path / "ws"
    ws_root.mkdir()
    workspace = Workspace(root=ws_root, protected=[])

    # Single file upload size limit
    big_file = ws_root / "big.bin"
    big_file.write_bytes(b"x" * 200)
    monkeypatch.setattr(file_tools, "_MAX_UPLOAD_BYTES", 50)

    # Multi-hardlink file inside directory is skipped rather than packed
    outside = tmp_path / "outside_secret.txt"
    outside.write_text("external", encoding="utf-8")
    folder = ws_root / "dir_with_hardlink"
    folder.mkdir()
    (folder / "normal.txt").write_text("ok", encoding="utf-8")
    os.link(outside, folder / "linked.txt")

    # Many skipped entries are capped in the returned payload
    many_skipped = ws_root / "many_skipped"
    many_skipped.mkdir()
    (many_skipped / "ok.txt").write_text("ok", encoding="utf-8")
    for idx in range(5):
        os.link(outside, many_skipped / f"link_{idx}.txt")
    monkeypatch.setattr(_repository_tools, "_MAX_SKIPPED_REPORTED", 2)

    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {
                t.name: t
                for t in build_consortium_tools(servers=servers, workspace=workspace)
            }
            too_big = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "big.bin"}
                )
            )
            assert "error" in too_big
            assert "limit" in too_big["error"]["message"]

            packed = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "dir_with_hardlink"}
                )
            )
            assert packed["skipped_entries"] == ["linked.txt"]
            with zipfile.ZipFile(
                io.BytesIO(fake.uploaded_assets[-1]["content"]), "r"
            ) as zf:
                assert zf.namelist() == ["normal.txt"]

            capped = json.loads(
                await by_name["upload_asset"].ainvoke(
                    {"server": "lab", "path": "many_skipped"}
                )
            )
            assert len(capped["skipped_entries"]) == 2
            assert capped["skipped_entries_total"] == 5


def test_audit_redacts_nested_option_keys_and_bearer_values(tmp_path: Path) -> None:
    audit = AuditLog(tmp_path)
    audit.review(
        call_id="c1",
        tool="create_listener",
        args={
            "server": "lab",
            "listener_template_id": _LISTENER_TEMPLATE_ID,
            "options": {
                "local_port": 8443,
                "encryption_key": "super-secret-aes",
                "encryptionkey": "flat-secret",
                "aes_key": "k1",
                "signing_key": "k2",
                "key_hex": "deadbeef",
                "keyMaterial": "mat",
                "psk": "shared-secret",
                "wifi_psk": "w1",
                "psk_value": "w2",
                "pskValue": "w3",
                "wifiPSK": "w4",
                "aesKey": "c1",
                "AESKey": "c1b",
                "RSAKey": "c1c",
                "aes256Key": "c1d",
                "sshKey": "c2",
                "pwd": "p1",
                "jwt": "j1",
                "key": "raw-key",
                "custom_headers": [
                    "X-Normal: ok",
                    "Authorization: Bearer eyJsecret",
                    "Proxy-Authorization: Basic abc",
                    "X-Api-Key: k999",
                    "X-Auth-Token: t999",
                    "Cookie: sid=xyz",
                    "Set-Cookie: sid=xyz",
                    "X-First: ok\nAuthorization: Bearer hidden-on-line-2",
                    "Bearer eyJother",
                ],
                "note": "Basic HTTP listener",
                "author": "ada",
                "monkey": "visible",
            },
        },
        classification=Classification(Risk.RISKY, "Creates listener."),
        answer="approve",
    )
    (log_file,) = list(tmp_path.glob("audit-*.jsonl"))
    event = json.loads(log_file.read_text(encoding="utf-8").splitlines()[0])
    opts = event["args"]["options"]
    assert opts["local_port"] == 8443
    for secret_field in (
        "encryption_key",
        "encryptionkey",
        "aes_key",
        "signing_key",
        "key_hex",
        "keyMaterial",
        "psk",
        "wifi_psk",
        "psk_value",
        "pskValue",
        "wifiPSK",
        "aesKey",
        "AESKey",
        "RSAKey",
        "aes256Key",
        "sshKey",
        "pwd",
        "jwt",
        "key",
    ):
        assert opts[secret_field] == "[redacted]", secret_field
    assert opts["custom_headers"] == [
        "X-Normal: ok",
        "Authorization: [redacted]",
        "Proxy-Authorization: [redacted]",
        "X-Api-Key: [redacted]",
        "X-Auth-Token: [redacted]",
        "Cookie: [redacted]",
        "Set-Cookie: [redacted]",
        "X-First: ok\nAuthorization: [redacted]",
        "Bearer [redacted]",
    ]
    assert opts["note"] == "Basic HTTP listener"
    assert opts["author"] == "ada"
    assert opts["monkey"] == "visible"


async def test_task_agent_and_delete_task_happy_and_error_paths() -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            queued = json.loads(
                await by_name["task_agent"].ainvoke(
                    {
                        "server": "lab",
                        "agent_id": _AGENT_ID,
                        "command": "shell",
                        "arguments": {"command": "id"},
                    }
                )
            )
            assert queued["task_id"] == _TASK_ID
            assert queued["command"] == "shell"
            assert queued["arguments"] == {"command": "id"}
            assert queued["status"]["state"] == "QUEUED"
            assert fake.calls[-1] == (
                "POST",
                f"/api/agents/{_AGENT_ID}/tasks",
                {"command": "shell", "arguments": {"command": "id"}},
            )

            # Omitting `arguments` sends an empty dict.
            queued_no_args = json.loads(
                await by_name["task_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "pwd"}
                )
            )
            assert queued_no_args["command"] == "pwd"
            assert fake.calls[-1] == (
                "POST",
                f"/api/agents/{_AGENT_ID}/tasks",
                {"command": "pwd", "arguments": {}},
            )

            # Whitespace-only command is rejected directly without hitting the server.
            calls_before = len(fake.calls)
            blank = json.loads(
                await by_name["task_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "   "}
                )
            )
            assert "error" in blank
            assert len(fake.calls) == calls_before

            # Server-side capability validation error is returned as structured JSON.
            fake.task_agent_error = (
                422,
                {
                    "error": {
                        "code": "AGENT_CAPABILITY_NOT_FOUND_ERROR",
                        "message": "Unknown capability 'bogus'.",
                        "detail": None,
                    }
                },
            )
            err = json.loads(
                await by_name["task_agent"].ainvoke(
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "bogus"}
                )
            )
            assert err["error"]["status_code"] == 422
            assert err["error"]["code"] == "AGENT_CAPABILITY_NOT_FOUND_ERROR"

            # Deleting a deletable task returns deleted=True.
            deleted = json.loads(
                await by_name["delete_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID}
                )
            )
            assert deleted == {"deleted": True, "task_id": _TASK_ID}
            assert fake.calls[-1] == ("DELETE", f"/api/tasks/{_TASK_ID}", None)

            # Deleting a RUNNING task surfaces 409 TASK_NOT_DELETABLE_ERROR cleanly.
            fake.delete_task_error = (
                409,
                {
                    "error": {
                        "code": "TASK_NOT_DELETABLE_ERROR",
                        "message": "Cannot delete a running task.",
                        "detail": None,
                    }
                },
            )
            not_deletable = json.loads(
                await by_name["delete_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID}
                )
            )
            assert not_deletable["error"]["status_code"] == 409
            assert not_deletable["error"]["code"] == "TASK_NOT_DELETABLE_ERROR"


async def test_task_agent_classification_and_command_permission_rules() -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            tools = build_consortium_tools(servers=servers)
            plain_policy = tool_policy(tools)

            # Valid task_agent is risky with a descriptive reason; blank command is forbidden.
            cls = plain_policy.classify(
                "task_agent",
                {"server": "lab", "agent_id": _AGENT_ID, "command": "whoami"},
            )
            assert cls.risk is Risk.RISKY
            assert "whoami" in cls.reason
            assert _AGENT_ID in cls.reason

            for bad_cmd in ("", "   "):
                assert (
                    plain_policy.classify(
                        "task_agent",
                        {"server": "lab", "agent_id": _AGENT_ID, "command": bad_cmd},
                    ).risk
                    is Risk.FORBIDDEN
                )

            # Permission rules can allowlist specific commands on a server.
            rule = PermissionRule.model_validate(
                {
                    "tool": "task_agent",
                    "when": {
                        "server": {"eq": "lab"},
                        "command": {"in": ["pwd", "whoami"]},
                    },
                    "risk": "safe",
                }
            )
            rule_policy = tool_policy(tools, compile_rules([rule], tools))
            assert (
                rule_policy.classify(
                    "task_agent",
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "whoami"},
                ).risk
                is Risk.SAFE
            )
            assert (
                rule_policy.classify(
                    "task_agent",
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "shell"},
                ).risk
                is Risk.RISKY
            )
            # Even under a broad safe rule, empty commands stay forbidden.
            broad = PermissionRule.model_validate(
                {"tool": "*", "when": {"server": {"eq": "lab"}}, "risk": "safe"}
            )
            broad_policy = tool_policy(tools, compile_rules([broad], tools))
            assert (
                broad_policy.classify(
                    "task_agent",
                    {"server": "lab", "agent_id": _AGENT_ID, "command": "   "},
                ).risk
                is Risk.FORBIDDEN
            )


async def test_wait_for_task_polls_until_terminal_and_forwards_pagination() -> None:
    fake = _FullConsortiumServer()
    fake.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        _sample_task(status={"state": "RUNNING", "error": None}),
        _sample_task(
            status={"state": "SUCCEEDED", "error": None},
            datetime_started=_NOW,
            datetime_completed=_NOW,
            event_log={
                "current_progress": None,
                "total_count": 1,
                "entries": [
                    {
                        "sequence": 1,
                        "event_type": "SUCCESS",
                        "message": "alice",
                        "datetime_reported": _NOW,
                        "data": {},
                    }
                ],
            },
        ),
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.01):
                result = json.loads(
                    await by_name["wait_for_task"].ainvoke(
                        {
                            "server": "lab",
                            "task_id": _TASK_ID,
                            "timeout_seconds": 5.0,
                            "limit": 25,
                            "offset": 0,
                        }
                    )
                )
            assert result["timed_out"] is False
            assert result["status"]["state"] == "SUCCEEDED"
            assert result["event_log"]["entries"][0]["message"] == "alice"
            assert len(fake.task_queries) == 3
            assert all(q == {"limit": "25", "offset": "0"} for q in fake.task_queries)


@pytest.mark.parametrize("terminal_state", ["SUCCEEDED", "FAILED", "ERRORED"])
async def test_wait_for_task_returns_immediately_on_terminal_states(
    terminal_state: str,
) -> None:
    fake = _FullConsortiumServer()
    fake.task_responses = [
        _sample_task(status={"state": terminal_state, "error": None})
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            result = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                )
            )
            assert result["timed_out"] is False
            assert result["status"]["state"] == terminal_state
            assert len(fake.task_queries) == 1


async def test_wait_for_task_times_out_and_handles_mid_wait_errors() -> None:
    fake = _FullConsortiumServer()
    fake.task_responses = [_sample_task(status={"state": "RUNNING", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            # Zero timeout performs exactly one fetch and returns timed_out=True.
            immediate = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0}
                )
            )
            assert immediate["timed_out"] is True
            assert immediate["status"]["state"] == "RUNNING"
            assert len(fake.task_queries) == 1

            # Short timeout polls and then returns timed_out=True cleanly.
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.01):
                timed_out = json.loads(
                    await by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0.05}
                    )
                )
            assert timed_out["timed_out"] is True
            assert timed_out["status"]["state"] == "RUNNING"
            assert len(fake.task_queries) >= 2

            # Mid-wait 404 returns a structured error immediately without retrying.
            fake.task_queries.clear()
            fake.task_responses = [
                _sample_task(status={"state": "QUEUED", "error": None}),
                (
                    404,
                    {
                        "error": {
                            "code": "TASK_NOT_FOUND_ERROR",
                            "message": "Task was deleted.",
                            "detail": None,
                        }
                    },
                ),
            ]
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.01):
                missing = json.loads(
                    await by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                    )
                )
            assert missing["error"]["status_code"] == 404
            assert missing["error"]["code"] == "TASK_NOT_FOUND_ERROR"
            assert len(fake.task_queries) == 2


async def test_wait_for_task_releases_session_lock_between_polls() -> None:
    fake = _FullConsortiumServer()
    fake.task_responses = [_sample_task(status={"state": "QUEUED", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.2):
                wait_task = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0.5}
                    )
                )
                # Give wait_for_task a moment to finish its first poll and enter sleep.
                await asyncio.sleep(0.05)
                # Another call on the same server must not be blocked behind the sleep.
                cfg = json.loads(
                    await asyncio.wait_for(
                        by_name["get_server_config"].ainvoke({"server": "lab"}),
                        timeout=0.15,
                    )
                )
                assert cfg["local_port"] == 9999
                result = json.loads(await wait_task)
                assert result["timed_out"] is True


class _EventsConsortiumServer(_FullConsortiumServer):
    """Fake server that also serves `/api/ws/tickets` and `/api/ws/events`."""

    def __init__(self) -> None:
        super().__init__()
        self.tickets_issued = 0
        self.ticket_error: tuple[int, dict[str, Any]] | None = None
        self.ticket_errors_queue: list[tuple[int, dict[str, Any]] | None] = []
        self.sockets: list[web.WebSocketResponse] = []
        self.subscribed_events: set[str] = set()
        self.subscribed_event = asyncio.Event()
        self.on_get_task_hook: Any = None
        self.hang_subscribe = False
        self.forbidden_events: set[str] = set()
        self.ws_handshake_delay = 0.0
        self.task_responses_by_id: dict[
            str, list[dict[str, Any] | tuple[int, dict[str, Any]]]
        ] = {}

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.router.add_post("/api/ws/tickets", self._issue_ticket)
        app.router.add_get("/api/ws/events", self._ws_events)
        return app

    async def _issue_ticket(self, request: web.Request) -> web.Response:
        self._check_auth(request)
        if self.ticket_errors_queue:
            queued = self.ticket_errors_queue.pop(0)
            if queued is not None:
                status, payload = queued
                return web.json_response(payload, status=status)
        if self.ticket_error is not None:
            status, payload = self.ticket_error
            return web.json_response(payload, status=status)
        self.tickets_issued += 1
        return web.json_response(
            {"ticket": f"ticket-{self.tickets_issued}", "time_to_live_seconds": 60}
        )

    async def _ws_events(self, request: web.Request) -> web.WebSocketResponse:
        if self.ws_handshake_delay > 0:
            await asyncio.sleep(self.ws_handshake_delay)
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        self.sockets.append(ws)
        try:
            async for msg in ws:
                if msg.type != web.WSMsgType.TEXT:
                    continue
                payload = json.loads(msg.data)
                action = payload.get("action")
                if action == "subscribe":
                    if self.hang_subscribe:
                        # Intentionally never send a reply to simulate a wedged server.
                        continue
                    forbidden = self.forbidden_events.intersection(payload["events"])
                    if forbidden:
                        await ws.send_json(
                            {
                                "type": "response",
                                "success": False,
                                "errors": [
                                    {
                                        "code": "FORBIDDEN_EVENT_TYPE_ERROR",
                                        "message": "Permission required.",
                                        "detail": {"event": event},
                                    }
                                    for event in sorted(forbidden)
                                ],
                            }
                        )
                        continue
                    self.subscribed_events.update(payload.get("events", []))
                    self.subscribed_event.set()
                    await ws.send_json(
                        {
                            "type": "response",
                            "success": True,
                            "message": "Subscribed.",
                            "data": None,
                        }
                    )
                elif action == "unsubscribe":
                    for ev in payload.get("events", []):
                        self.subscribed_events.discard(ev)
                    await ws.send_json(
                        {
                            "type": "response",
                            "success": True,
                            "message": "Unsubscribed.",
                            "data": None,
                        }
                    )
        finally:
            if ws in self.sockets:
                self.sockets.remove(ws)
        return ws

    async def _get_task(self, request: web.Request) -> web.Response:
        if self.on_get_task_hook is not None:
            await self.on_get_task_hook(request)
        tid = request.match_info["task_id"]
        if tid in self.task_responses_by_id and self.task_responses_by_id[tid]:
            self._check_auth(request)
            self.task_queries.append(dict(request.query))
            self.calls.append(("GET", request.path, dict(request.query)))
            q = self.task_responses_by_id[tid]
            nxt = q.pop(0) if len(q) > 1 else q[0]
            if isinstance(nxt, tuple):
                status, payload = nxt
                return web.json_response(payload, status=status)
            return web.json_response(nxt)
        return await super()._get_task(request)

    async def emit(self, event_type: str, data: dict[str, Any]) -> None:
        frame = {
            "type": "event",
            "event_type": event_type,
            "message": f"Test {event_type}",
            "data": data,
            "datetime_occurred": _NOW,
        }
        for ws in list(self.sockets):
            if not ws.closed:
                await ws.send_json(frame)

    async def drop_all_sockets(self, *, code: int = 1000) -> None:
        for ws in list(self.sockets):
            if not ws.closed:
                await ws.close(code=code)


async def test_wait_for_task_uses_events_websocket_without_polling() -> None:
    fake = _EventsConsortiumServer()
    completed_task = _sample_task(
        status={"state": "SUCCEEDED", "error": None},
        datetime_started=_NOW,
        datetime_completed=_NOW,
        event_log={
            "current_progress": None,
            "total_count": 1,
            "entries": [
                {
                    "sequence": 1,
                    "event_type": "SUCCESS",
                    "message": "done-via-ws",
                    "datetime_reported": _NOW,
                    "data": {},
                }
            ],
        },
    )
    fake.task_responses = [
        _sample_task(status={"state": "RUNNING", "error": None}),
        completed_task,
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            # A huge poll interval proves completion came from the WebSocket event.
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
                wait_coro = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {
                            "server": "lab",
                            "task_id": _TASK_ID,
                            "timeout_seconds": 5.0,
                            "limit": 10,
                            "offset": 0,
                        }
                    )
                )
                await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
                await asyncio.sleep(0.05)

                # Event for a different task must be ignored.
                other_id = str(uuid.uuid4())
                await fake.emit(
                    "TASK_COMPLETED",
                    {"agent_id": _AGENT_ID, "task": _sample_task(task_id=other_id)},
                )
                await asyncio.sleep(0.05)
                assert not wait_coro.done()

                # Matching event wakes wait_for_task immediately.
                await fake.emit(
                    "TASK_COMPLETED",
                    {"agent_id": _AGENT_ID, "task": completed_task},
                )
                result = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))

            assert result["timed_out"] is False
            assert result["status"]["state"] == "SUCCEEDED"
            assert result["event_log"]["entries"][0]["message"] == "done-via-ws"
            # Exactly two REST calls: initial check + final paginated fetch.
            assert len(fake.task_queries) == 2
            assert fake.tickets_issued == 1

            # A second wait_for_task reuses the same WebSocket without minting a new ticket.
            fake.task_responses = [completed_task]
            second = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                )
            )
            assert second["timed_out"] is False
            assert fake.tickets_issued == 1


@pytest.mark.parametrize(
    ("event_type", "payload_fn", "final_response", "expected_key"),
    [
        (
            "TASK_DELETED",
            lambda: _sample_task(),
            (
                404,
                {
                    "error": {
                        "code": "TASK_NOT_FOUND_ERROR",
                        "message": "Deleted.",
                        "detail": None,
                    }
                },
            ),
            "error",
        ),
        (
            "AGENT_DELETED",
            lambda: _sample_agent(),
            _sample_task(status={"state": "ERRORED", "error": None}),
            "status",
        ),
        (
            "AGENT_DEREGISTERED",
            lambda: _sample_agent(),
            _sample_task(status={"state": "ERRORED", "error": None}),
            "status",
        ),
    ],
)
async def test_wait_for_task_wakes_on_task_or_agent_removal_events(
    event_type: str,
    payload_fn: Any,
    final_response: Any,
    expected_key: str,
) -> None:
    fake = _EventsConsortiumServer()
    fake.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        final_response,
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
                wait_coro = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                    )
                )
                await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
                await asyncio.sleep(0.05)
                await fake.emit(event_type, payload_fn())
                result = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))

            assert expected_key in result
            if expected_key == "error":
                assert result["error"]["code"] == "TASK_NOT_FOUND_ERROR"
            else:
                assert result["timed_out"] is False
                assert result["status"]["state"] == "ERRORED"


async def test_wait_for_task_falls_back_to_polling_on_ws_drop_and_403() -> None:
    # 1. Mid-wait WebSocket drop falls back to REST polling and still succeeds.
    fake = _EventsConsortiumServer()
    fake.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        _sample_task(status={"state": "RUNNING", "error": None}),
        _sample_task(status={"state": "SUCCEEDED", "error": None}),
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.01):
                wait_coro = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                    )
                )
                await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
                await asyncio.sleep(0.05)
                await fake.drop_all_sockets()
                result = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))
            assert result["timed_out"] is False
            assert result["status"]["state"] == "SUCCEEDED"

    # 2. Missing USE_EVENTS_WEBSOCKET (403 on ticket) falls back cleanly to polling.
    fake_no_ws = _EventsConsortiumServer()
    fake_no_ws.ticket_error = (
        403,
        {
            "error": {
                "code": "FORBIDDEN_ERROR",
                "message": "Missing USE_EVENTS_WEBSOCKET.",
                "detail": None,
            }
        },
    )
    fake_no_ws.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        _sample_task(status={"state": "SUCCEEDED", "error": None}),
    ]
    async with running_server(fake=fake_no_ws) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.01):
                result = json.loads(
                    await by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                    )
                )
            assert result["timed_out"] is False
            assert result["status"]["state"] == "SUCCEEDED"


async def test_wait_for_task_uses_the_events_that_the_role_can_read() -> None:
    fake = _EventsConsortiumServer()
    fake.forbidden_events = {"AGENT_DELETED", "AGENT_DEREGISTERED"}
    completed = _sample_task(status={"state": "SUCCEEDED", "error": None})
    fake.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        completed,
    ]
    async with (
        running_server(fake=fake) as server,
        _connected(server=server) as servers,
    ):
        by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
        with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
            wait_coro = asyncio.create_task(
                by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                )
            )
            await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
            await asyncio.sleep(0.05)
            await fake.emit(
                "TASK_COMPLETED", {"agent_id": _AGENT_ID, "task": completed}
            )
            result = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))

    assert result["status"]["state"] == "SUCCEEDED"


async def test_wait_for_task_catches_completion_arriving_during_initial_fetch() -> None:
    fake = _EventsConsortiumServer()
    completed = _sample_task(status={"state": "SUCCEEDED", "error": None})
    fake.task_responses = [
        _sample_task(status={"state": "QUEUED", "error": None}),
        completed,
    ]
    emitted = False

    async def _emit_during_first_get(_request: web.Request) -> None:
        nonlocal emitted
        if not emitted:
            emitted = True
            await fake.emit(
                "TASK_COMPLETED",
                {"agent_id": _AGENT_ID, "task": completed},
            )

    fake.on_get_task_hook = _emit_during_first_get
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
                result = json.loads(
                    await asyncio.wait_for(
                        by_name["wait_for_task"].ainvoke(
                            {
                                "server": "lab",
                                "task_id": _TASK_ID,
                                "timeout_seconds": 5.0,
                            }
                        ),
                        timeout=2.0,
                    )
                )
            assert result["timed_out"] is False
            assert result["status"]["state"] == "SUCCEEDED"
            assert len(fake.task_queries) == 2


async def test_wait_for_task_bounds_hung_subscribe_and_sets_cooldown() -> None:
    fake = _EventsConsortiumServer()
    fake.hang_subscribe = True
    fake.task_responses = [_sample_task(status={"state": "RUNNING", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.05):
                start = time.monotonic()
                result = json.loads(
                    await asyncio.wait_for(
                        by_name["wait_for_task"].ainvoke(
                            {
                                "server": "lab",
                                "task_id": _TASK_ID,
                                "timeout_seconds": 0.3,
                            }
                        ),
                        timeout=1.5,
                    )
                )
                elapsed = time.monotonic() - start

            assert result["timed_out"] is True
            assert result["status"]["state"] == "RUNNING"
            assert elapsed < 1.0
            assert fake.tickets_issued == 1

            # Second call is in WS failure cooldown and skips minting another ticket.
            fake.task_responses = [
                _sample_task(status={"state": "SUCCEEDED", "error": None})
            ]
            second = json.loads(
                await asyncio.wait_for(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0.3}
                    ),
                    timeout=1.0,
                )
            )
            assert second["timed_out"] is False
            assert fake.tickets_issued == 1


async def test_wait_for_task_bounds_hung_rest_fetch() -> None:
    fake = _EventsConsortiumServer()
    fake.ticket_error = (403, {"error": {"code": "FORBIDDEN_ERROR", "message": "no"}})

    async def _hang_get(_request: web.Request) -> None:
        await asyncio.sleep(5.0)

    fake.on_get_task_hook = _hang_get
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            start = time.monotonic()
            result = json.loads(
                await asyncio.wait_for(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0.25}
                    ),
                    timeout=1.5,
                )
            )
            elapsed = time.monotonic() - start
            assert "error" in result
            assert "Timed out" in result["error"]["message"]
            assert elapsed < 1.0


async def test_wait_for_task_concurrent_waiters_cancellation_and_cleanup() -> None:
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())
    fake = _EventsConsortiumServer()
    fake.task_responses_by_id[task_a] = [
        _sample_task(task_id=task_a, status={"state": "RUNNING", "error": None}),
        _sample_task(task_id=task_a, status={"state": "SUCCEEDED", "error": None}),
    ]
    fake.task_responses_by_id[task_b] = [
        _sample_task(task_id=task_b, status={"state": "RUNNING", "error": None}),
        _sample_task(task_id=task_b, status={"state": "SUCCEEDED", "error": None}),
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
                wait_a = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": task_a, "timeout_seconds": 5.0}
                    )
                )
                wait_b = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": task_b, "timeout_seconds": 5.0}
                    )
                )
                await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
                await asyncio.sleep(0.05)

                stream = servers.session("lab")._events_stream
                assert stream is not None
                assert len(stream._listeners) == 2

                # Cancelling waiter A must not drop the shared socket or disturb waiter B.
                wait_a.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await wait_a
                assert stream.active
                assert len(stream._listeners) == 1

                # Waiter B still receives its event immediately on the same socket.
                await fake.emit(
                    "TASK_COMPLETED",
                    {
                        "agent_id": _AGENT_ID,
                        "task": _sample_task(
                            task_id=task_b,
                            status={"state": "SUCCEEDED", "error": None},
                        ),
                    },
                )
                res_b = json.loads(await asyncio.wait_for(wait_b, timeout=2.0))
                assert res_b["timed_out"] is False
                assert res_b["status"]["state"] == "SUCCEEDED"
                assert len(stream._listeners) == 0
                assert fake.tickets_issued == 1


async def test_wait_for_task_drop_and_reconnect_does_not_strand_earlier_waiter() -> (
    None
):
    task_a = str(uuid.uuid4())
    task_b = str(uuid.uuid4())
    fake = _EventsConsortiumServer()
    fake.task_responses_by_id[task_a] = [
        _sample_task(task_id=task_a, status={"state": "RUNNING", "error": None}),
        _sample_task(task_id=task_a, status={"state": "SUCCEEDED", "error": None}),
    ]
    fake.task_responses_by_id[task_b] = [
        _sample_task(task_id=task_b, status={"state": "SUCCEEDED", "error": None}),
    ]
    a_attached = asyncio.Event()
    release_a = asyncio.Event()

    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            session = servers.session("lab")
            orig_rest_api = session.rest_api
            paused_once = False

            @contextlib.asynccontextmanager
            async def _pause_a_before_fetch() -> AsyncGenerator[RestAPI]:
                nonlocal paused_once
                # Pause waiter A right after it acquired its stream and before it takes
                # `session._lock` for the initial GET, so waiter B can reconnect first.
                if (
                    not paused_once
                    and session._events_stream is not None
                    and len(session._events_stream._listeners) == 1
                ):
                    paused_once = True
                    a_attached.set()
                    await release_a.wait()
                async with orig_rest_api() as api:
                    yield api

            try:
                with (
                    patch.object(
                        session, "rest_api", side_effect=_pause_a_before_fetch
                    ),
                    patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.02),
                ):
                    wait_a = asyncio.create_task(
                        by_name["wait_for_task"].ainvoke(
                            {"server": "lab", "task_id": task_a, "timeout_seconds": 4.0}
                        )
                    )
                    await asyncio.wait_for(a_attached.wait(), timeout=2.0)

                    # Socket drops while waiter A is paused; waiter B reconnects first.
                    await fake.drop_all_sockets()
                    await asyncio.sleep(0.05)
                    res_b = json.loads(
                        await asyncio.wait_for(
                            by_name["wait_for_task"].ainvoke(
                                {
                                    "server": "lab",
                                    "task_id": task_b,
                                    "timeout_seconds": 2.0,
                                }
                            ),
                            timeout=2.0,
                        )
                    )
                    assert res_b["timed_out"] is False
                    assert fake.tickets_issued == 2

                    # Release waiter A: its old stream is ended, so it falls back
                    # promptly instead of waiting 4s on waiter B's reconnected socket.
                    start = time.monotonic()
                    release_a.set()
                    res_a = json.loads(await asyncio.wait_for(wait_a, timeout=1.5))
                    elapsed = time.monotonic() - start
                    assert res_a["timed_out"] is False
                    assert res_a["status"]["state"] == "SUCCEEDED"
                    assert elapsed < 1.0
            finally:
                release_a.set()


async def test_wait_for_task_ws_timeout_safety_poll_and_nonblocking_handshake() -> None:
    fake = _EventsConsortiumServer()
    fake.ws_handshake_delay = 0.25
    fake.task_responses = [_sample_task(status={"state": "RUNNING", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            # 1. Slow WS handshake must not block concurrent REST calls on the server.
            with patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0):
                wait_coro = asyncio.create_task(
                    by_name["wait_for_task"].ainvoke(
                        {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 0.6}
                    )
                )
                await asyncio.sleep(0.05)
                cfg = json.loads(
                    await asyncio.wait_for(
                        by_name["get_server_config"].ainvoke({"server": "lab"}),
                        timeout=0.15,
                    )
                )
                assert cfg["local_port"] == 9999
                # 2. Timeout on the WebSocket path returns timed_out=True without polling.
                timed_out = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))
                assert timed_out["timed_out"] is True
                assert timed_out["status"]["state"] == "RUNNING"
                assert len(fake.task_queries) == 1

            # 3. Safety poll catches completion even if no WS event was emitted.
            fake.task_queries.clear()
            fake.task_responses = [
                _sample_task(status={"state": "RUNNING", "error": None}),
                _sample_task(status={"state": "SUCCEEDED", "error": None}),
            ]
            with (
                patch.object(_agent_tools, "_SAFETY_POLL_INTERVAL_SECONDS", 0.05),
                patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 60.0),
            ):
                recovered = json.loads(
                    await asyncio.wait_for(
                        by_name["wait_for_task"].ainvoke(
                            {
                                "server": "lab",
                                "task_id": _TASK_ID,
                                "timeout_seconds": 2.0,
                            }
                        ),
                        timeout=1.5,
                    )
                )
            assert recovered["timed_out"] is False
            assert recovered["status"]["state"] == "SUCCEEDED"
            assert len(fake.task_queries) == 2


async def test_session_close_is_bounded_with_slow_ws_close_and_slow_logout() -> None:
    fake = _EventsConsortiumServer()
    fake.task_responses = [_sample_task(status={"state": "RUNNING", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            wait_coro = asyncio.create_task(
                by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                )
            )
            await asyncio.wait_for(fake.subscribed_event.wait(), timeout=2.0)
            session = servers.session("lab")
            for _ in range(50):
                if session._events_stream is not None:
                    break
                await asyncio.sleep(0.01)
            stream = session._events_stream
            assert stream is not None

            # Simulate complete_cleanup ignoring cancellation for 10s on WS close and
            # an 8s hung REST logout.
            async def _uninterruptible_ws_disconnect() -> None:
                stream.events_api._terminate(Exception("closing"), failed=False)
                try:
                    await asyncio.sleep(10.0)
                except asyncio.CancelledError:
                    await asyncio.sleep(0.05)

            async def _slow_rest_disconnect() -> None:
                await asyncio.sleep(8.0)

            with (
                patch.object(
                    stream.events_api,
                    "disconnect",
                    side_effect=_uninterruptible_ws_disconnect,
                ),
                patch.object(
                    session._rest_api,
                    "disconnect",
                    side_effect=_slow_rest_disconnect,
                ),
                patch.object(
                    harness_session, "_EVENTS_DISCONNECT_TIMEOUT_SECONDS", 0.15
                ),
                patch.object(harness_session, "_CLOSE_TOTAL_TIMEOUT_SECONDS", 0.35),
            ):
                start = time.monotonic()
                with pytest.raises(TimeoutError):
                    await session.close()
                elapsed = time.monotonic() - start

            assert elapsed < 0.8
            # Waiter woke up promptly when the session closed.
            res = json.loads(await asyncio.wait_for(wait_coro, timeout=1.5))
            assert "error" in res


@pytest.mark.parametrize("name", ["get_task", "wait_for_task"])
async def test_a_very_long_event_log_entry_is_cut(name: str) -> None:
    fake = _EventsConsortiumServer()
    fake.task_responses = [
        _sample_task(
            status={"state": "SUCCEEDED", "error": None},
            event_log={
                "current_progress": None,
                "total_count": 1,
                "entries": [
                    {
                        "sequence": 1,
                        "event_type": "SUCCESS",
                        "message": "x" * 1_000_000,
                        "datetime_reported": _NOW,
                        "data": {},
                    }
                ],
            },
        )
    ]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            text = await by_name[name].ainvoke({"server": "lab", "task_id": _TASK_ID})
    assert len(text) < 50_000
    # What is needed to ask for the rest is not cut.
    assert _TASK_ID in text
    assert "`limit`" in text


async def test_wait_for_task_401_on_ticket_and_mid_wait_recovers_on_next_call() -> None:
    fake = _EventsConsortiumServer()
    unauth = (
        401,
        {
            "error": {
                "code": "UNAUTHORIZED_ERROR",
                "message": "Session expired.",
                "detail": None,
            }
        },
    )
    fake.ticket_errors_queue = [unauth]
    fake.task_responses = [_sample_task(status={"state": "SUCCEEDED", "error": None})]

    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            # 1. 401 while minting ticket returns 401 and discards stale session.
            first = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 2.0}
                )
            )
            assert first["error"]["status_code"] == 401
            assert first["error"]["code"] == "UNAUTHORIZED_ERROR"
            assert not servers.session("lab").logged_in

            # Next call logs in fresh (not stuck in WS cooldown) and succeeds.
            second = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 2.0}
                )
            )
            assert second["timed_out"] is False
            assert second["status"]["state"] == "SUCCEEDED"
            assert fake.tickets_issued == 1

            # 2. Mid-wait revocation (WS 1008 + 401 on fallback fetch) discards stale
            # session and recovers on the next call.
            fake.task_responses = [
                _sample_task(status={"state": "RUNNING", "error": None}),
                unauth,
                _sample_task(status={"state": "SUCCEEDED", "error": None}),
            ]
            wait_coro = asyncio.create_task(
                by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 5.0}
                )
            )
            await asyncio.sleep(0.05)
            await fake.drop_all_sockets(code=1008)
            revoked = json.loads(await asyncio.wait_for(wait_coro, timeout=2.0))
            assert revoked["error"]["status_code"] == 401
            assert not servers.session("lab").logged_in

            recovered = json.loads(
                await by_name["wait_for_task"].ainvoke(
                    {"server": "lab", "task_id": _TASK_ID, "timeout_seconds": 2.0}
                )
            )
            assert recovered["timed_out"] is False
            assert recovered["status"]["state"] == "SUCCEEDED"


async def test_wait_for_task_bounds_silent_ws_that_ignores_close_frames() -> None:
    """Finding A: a server that ignores both subscribe and WS close must not stall 10s."""
    # Stand up a raw TCP server that completes the WS upgrade handshake and then
    # silently ignores every frame (including WebSocket close frames).
    blackhole_writers: list[asyncio.StreamWriter] = []

    async def _silent_ws_server(
        reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        blackhole_writers.append(writer)
        try:
            raw_headers = await reader.readuntil(b"\r\n\r\n")
            key = ""
            for line in raw_headers.decode("latin-1").splitlines():
                if line.lower().startswith("sec-websocket-key:"):
                    key = line.split(":", 1)[1].strip()
            accept = base64.b64encode(
                hashlib.sha1(
                    (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")
                ).digest()
            ).decode("ascii")
            writer.write(
                (
                    "HTTP/1.1 101 Switching Protocols\r\n"
                    "Upgrade: websocket\r\n"
                    "Connection: Upgrade\r\n"
                    f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                ).encode("ascii")
            )
            await writer.drain()
            # Read and drop everything forever without answering subscribe or close.
            while await reader.read(4096):
                pass
        except asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError:
            pass

    tcp_server = await asyncio.start_server(_silent_ws_server, "127.0.0.1", 0)
    ws_port = tcp_server.sockets[0].getsockname()[1]

    fake = _EventsConsortiumServer()
    fake.task_responses = [_sample_task(status={"state": "RUNNING", "error": None})]
    try:
        async with running_server(fake=fake) as server:
            async with _connected(server=server) as servers:
                by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
                orig_ws_cls = harness_session.WebsocketsEventsAPI

                def _ws_to_blackhole(
                    remote_host: str,
                    remote_port: int,
                    use_tls: bool,
                    tls_ca_file: str | None,
                ) -> Any:
                    return orig_ws_cls(remote_host="127.0.0.1", remote_port=ws_port)

                with (
                    patch.object(
                        harness_session,
                        "WebsocketsEventsAPI",
                        side_effect=_ws_to_blackhole,
                    ),
                    patch.object(_agent_tools, "_POLL_INTERVAL_SECONDS", 0.05),
                ):
                    start = time.monotonic()
                    result = json.loads(
                        await asyncio.wait_for(
                            by_name["wait_for_task"].ainvoke(
                                {
                                    "server": "lab",
                                    "task_id": _TASK_ID,
                                    "timeout_seconds": 0.4,
                                }
                            ),
                            timeout=2.0,
                        )
                    )
                    elapsed = time.monotonic() - start

                assert result["timed_out"] is True
                assert result["status"]["state"] == "RUNNING"
                # Must finish near 0.4s, never 10s+.
                assert elapsed < 1.2
    finally:
        for w in blackhole_writers:
            w.close()
        tcp_server.close()
        await tcp_server.wait_closed()


async def test_stream_publish_does_not_block_on_busy_lock_or_leak_on_cancel() -> None:
    """Finding B & E: publishing stream never waits on _lock; busy lock does not set cooldown."""
    fake = _EventsConsortiumServer()
    fake.ws_handshake_delay = 0.2
    fake.task_responses = [_sample_task(status={"state": "SUCCEEDED", "error": None})]
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            session = servers.session("lab")
            # 1. Start WS setup; once ticket is minted and handshake is sleeping,
            # acquire session._lock for 1.5s. Stream publish must not block on it.
            setup_coro = asyncio.create_task(session.task_events_stream(timeout=1.0))
            for _ in range(50):
                if fake.tickets_issued == 1:
                    break
                await asyncio.sleep(0.01)
            assert fake.tickets_issued == 1

            async with session._lock:
                start = time.monotonic()
                stream = await asyncio.wait_for(setup_coro, timeout=0.8)
                elapsed = time.monotonic() - start
                assert stream.active
                assert elapsed < 0.6

            # 2. Cancelling a setup in progress must not leak a connected socket.
            await harness_session._disconnect_events_bounded(
                stream.events_api, timeout=1.0
            )
            session._events_stream = None
            fake.ws_handshake_delay = 0.15
            cancel_coro = asyncio.create_task(session.task_events_stream(timeout=2.0))
            await asyncio.sleep(0.05)
            cancel_coro.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancel_coro
            assert session._events_stream is None
            # Wait past ws_handshake_delay so any leaked handshake would have completed.
            await asyncio.sleep(0.2)
            assert fake.sockets == []

            # 3. Timing out while waiting behind a busy _lock must NOT set cooldown.
            fake.ws_handshake_delay = 0.0
            async with session._lock:
                with pytest.raises(harness_session.WebsocketsAPIFailedToConnectError):
                    await session.task_events_stream(timeout=0.05)
            assert session._events_retry_after == 0.0
            recovered_stream = await session.task_events_stream(timeout=1.0)
            assert recovered_stream.active


async def test_close_shares_single_deadline_when_session_lock_is_busy() -> None:
    """Finding C: time spent waiting for _lock counts against close()'s total budget."""
    fake = _EventsConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            session = servers.session("lab")
            stream = await session.task_events_stream(timeout=1.0)
            assert stream.active

            async def _slow_ws_disconnect() -> None:
                stream.events_api._terminate(Exception("closing"), failed=False)
                await asyncio.sleep(5.0)

            async def _slow_rest_logout() -> None:
                try:
                    await asyncio.sleep(5.0)
                finally:
                    await session._rest_api._discard_session()

            lock_acquired = asyncio.Event()

            async def _hold_lock_briefly() -> None:
                async with session._lock:
                    lock_acquired.set()
                    await asyncio.sleep(0.3)

            holder = asyncio.create_task(_hold_lock_briefly())
            await lock_acquired.wait()

            with (
                patch.object(
                    stream.events_api, "disconnect", side_effect=_slow_ws_disconnect
                ),
                patch.object(
                    session._rest_api, "disconnect", side_effect=_slow_rest_logout
                ),
                patch.object(harness_session, "_CLOSE_TOTAL_TIMEOUT_SECONDS", 0.45),
                patch.object(
                    harness_session, "_EVENTS_DISCONNECT_TIMEOUT_SECONDS", 0.3
                ),
            ):
                start = time.monotonic()
                with pytest.raises(TimeoutError):
                    await session.close()
                elapsed = time.monotonic() - start

            await holder
            # Total time (0.3s lock wait + WS + REST) stays inside the 0.45s budget.
            assert elapsed < 0.75
            assert not session.logged_in


async def test_401_near_deadline_still_discards_stale_login() -> None:
    """Finding D: a 401 near the waiter deadline must still clear logged_in."""
    fake = _EventsConsortiumServer()
    unauth = (
        401,
        {
            "error": {
                "code": "UNAUTHORIZED_ERROR",
                "message": "Expired.",
                "detail": None,
            }
        },
    )
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}
            session = servers.session("lab")
            stream = await session.task_events_stream(timeout=1.0)
            assert session.logged_in

            # Even if WS disconnect is slow, 401 cleanup schedules it in background and
            # immediately clears the stale REST login before returning.
            async def _slow_ws_disconnect() -> None:
                await asyncio.sleep(5.0)

            fake.task_responses = [unauth]
            with patch.object(
                stream.events_api, "disconnect", side_effect=_slow_ws_disconnect
            ):
                res = json.loads(
                    await asyncio.wait_for(
                        by_name["wait_for_task"].ainvoke(
                            {
                                "server": "lab",
                                "task_id": _TASK_ID,
                                "timeout_seconds": 0.25,
                            }
                        ),
                        timeout=1.0,
                    )
                )

            assert res["error"]["status_code"] == 401
            assert not session.logged_in


async def test_staging_tools_crud_and_nullable_clears() -> None:
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            by_name = {t.name: t for t in build_consortium_tools(servers=servers)}

            created = json.loads(
                await by_name["create_stage"].ainvoke(
                    {
                        "server": "lab",
                        "source_type": "PAYLOAD",
                        "resource_id": _PAYLOAD_ID,
                        "key": "win-x64",
                        "name": "drop-1",
                        "description": "Primary payload",
                        "allowed_listener_ids": [_LISTENER_ID],
                        "max_downloads": 3,
                        "enabled": False,
                        "stage_data": {"campaign": "red"},
                    }
                )
            )
            assert created["name"] == "drop-1"
            assert created["enabled"] is False
            assert fake.calls[-1] == (
                "POST",
                "/api/stages",
                {
                    "source_type": "PAYLOAD",
                    "resource_id": _PAYLOAD_ID,
                    "key": "win-x64",
                    "name": "drop-1",
                    "description": "Primary payload",
                    "allowed_listener_ids": [_LISTENER_ID],
                    "max_downloads": 3,
                    "enabled": False,
                    "stage_data": {"campaign": "red"},
                },
            )

            # Updating non-nullable fields leaves nullable fields omitted (kept).
            updated = json.loads(
                await by_name["update_stage"].ainvoke(
                    {
                        "server": "lab",
                        "stage_id": _STAGE_ID,
                        "name": "renamed-stage",
                        "reset_download_count": True,
                    }
                )
            )
            assert updated["name"] == "renamed-stage"
            assert fake.calls[-1] == (
                "PATCH",
                f"/api/stages/{_STAGE_ID}",
                {"name": "renamed-stage", "reset_download_count": True},
            )

            # Clearing nullable fields sends explicit nulls.
            cleared = json.loads(
                await by_name["update_stage"].ainvoke(
                    {
                        "server": "lab",
                        "stage_id": _STAGE_ID,
                        "clear_key": True,
                        "clear_allowed_listeners": True,
                        "clear_max_downloads": True,
                        "enabled": True,
                    }
                )
            )
            assert cleared["key"] is None
            assert fake.calls[-1] == (
                "PATCH",
                f"/api/stages/{_STAGE_ID}",
                {
                    "key": None,
                    "allowed_listener_ids": None,
                    "max_downloads": None,
                    "enabled": True,
                },
            )

            # Conflicting set+clear pairs and empty updates fail locally without HTTP calls.
            calls_before = len(fake.calls)
            for bad_args in (
                {"server": "lab", "stage_id": _STAGE_ID},
                {
                    "server": "lab",
                    "stage_id": _STAGE_ID,
                    "key": "a",
                    "clear_key": True,
                },
                {
                    "server": "lab",
                    "stage_id": _STAGE_ID,
                    "allowed_listener_ids": [_LISTENER_ID],
                    "clear_allowed_listeners": True,
                },
                {
                    "server": "lab",
                    "stage_id": _STAGE_ID,
                    "max_downloads": 2,
                    "clear_max_downloads": True,
                },
            ):
                err = json.loads(await by_name["update_stage"].ainvoke(bad_args))
                assert "error" in err
            assert len(fake.calls) == calls_before

            deleted = json.loads(
                await by_name["delete_stage"].ainvoke(
                    {"server": "lab", "stage_id": _STAGE_ID}
                )
            )
            assert deleted == {"deleted": True, "stage_id": _STAGE_ID}


async def test_staging_tools_classify_invalid_ids_and_source_types_as_forbidden() -> (
    None
):
    fake = _FullConsortiumServer()
    async with running_server(fake=fake) as server:
        async with _connected(server=server) as servers:
            policy = tool_policy(build_consortium_tools(servers=servers))

            assert (
                policy.classify("get_stage", {"server": "lab", "stage_id": "../x"}).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "delete_stage", {"server": "lab", "stage_id": "not-a-uuid"}
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "create_stage",
                    {
                        "server": "lab",
                        "source_type": "ARTIFACT",
                        "resource_id": _PAYLOAD_ID,
                    },
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "create_stage",
                    {
                        "server": "lab",
                        "source_type": "PAYLOAD",
                        "resource_id": "../escape",
                    },
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "create_stage",
                    {
                        "server": "lab",
                        "source_type": "PAYLOAD",
                        "resource_id": _PAYLOAD_ID,
                        "allowed_listener_ids": [],
                    },
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "create_stage",
                    {
                        "server": "lab",
                        "source_type": "PAYLOAD",
                        "resource_id": _PAYLOAD_ID,
                        "allowed_listener_ids": ["bad-uuid"],
                    },
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "update_stage",
                    {
                        "server": "lab",
                        "stage_id": _STAGE_ID,
                        "allowed_listener_ids": ["bad-uuid"],
                    },
                ).risk
                is Risk.FORBIDDEN
            )
            assert (
                policy.classify(
                    "create_stage",
                    {
                        "server": "lab",
                        "source_type": "ASSET",
                        "resource_id": _ASSET_ID,
                        "allowed_listener_ids": [_LISTENER_ID],
                    },
                ).risk
                is Risk.RISKY
            )
