import asyncio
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
from consortium.harness.tools import _repository_tools, file_tools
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
_LISTENER_ID = str(uuid.uuid4())
_LISTENER_TEMPLATE_ID = str(uuid.uuid4())
_AGENT_TEMPLATE_ID = str(uuid.uuid4())
_GENERATOR_ID = str(uuid.uuid4())
_PAYLOAD_ID = str(uuid.uuid4())
_ARTIFACT_ID = str(uuid.uuid4())
_ASSET_ID = str(uuid.uuid4())

_AGENT_TYPE: dict[str, Any] = {
    "name": "consortium/eula/python",
    "agent_capabilities": {},
}

_LISTENER_TYPE: dict[str, Any] = {
    "name": "consortium/http",
    "registered_compatible_agent_types": ["consortium/eula/python"],
}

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
            "user_account": {"username": "admin", "role": "ADMIN"},
            "resolved_user_account": None,
        },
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

    def build_app(self) -> web.Application:
        app = super().build_app()
        app.router.add_get("/api/server/config", self._server_config)

        # Listeners
        app.router.add_post(
            "/api/listener-templates/{listener_template_id}", self._create_listener
        )
        app.router.add_patch("/api/listeners/{listener_id}", self._update_listener)
        app.router.add_delete("/api/listeners/{listener_id}", self._delete_listener)
        app.router.add_post("/api/listeners/{listener_id}/start", self._start_listener)
        app.router.add_post("/api/listeners/{listener_id}/stop", self._stop_listener)
        app.router.add_post(
            "/api/listeners/{listener_id}/cancel", self._cancel_listener
        )

        # Agent generators
        app.router.add_post(
            "/api/agent-templates/{agent_template_id}", self._create_generator
        )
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

        # Agents
        app.router.add_patch("/api/agents/{agent_id}", self._update_agent)
        app.router.add_delete("/api/agents/{agent_id}", self._delete_agent)

        # Repository: payloads, artifacts, assets
        app.router.add_get("/api/payloads/download/{resource_id}", self._dl_payload)
        app.router.add_get("/api/payloads/{resource_id}", self._get_payload)
        app.router.add_patch("/api/payloads/{resource_id}", self._update_payload)
        app.router.add_delete("/api/payloads/{resource_id}", self._delete_payload)

        app.router.add_get("/api/artifacts/download/{resource_id}", self._dl_artifact)
        app.router.add_get("/api/artifacts/{resource_id}", self._get_artifact)
        app.router.add_patch("/api/artifacts/{resource_id}", self._update_artifact)
        app.router.add_delete("/api/artifacts/{resource_id}", self._delete_artifact)

        app.router.add_post("/api/assets/upload", self._upload_asset)
        app.router.add_get("/api/assets/download/{resource_id}", self._dl_asset)
        app.router.add_get("/api/assets/{resource_id}", self._get_asset)
        app.router.add_patch("/api/assets/{resource_id}", self._update_asset)
        app.router.add_delete("/api/assets/{resource_id}", self._delete_asset)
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

            # Agent tasking, IAM, transfer (no workspace), and old split names excluded.
            for omitted in (
                "task_agent",
                "delete_task",
                "list_users",
                "create_user_account",
                "list_roles",
                "download_resource",
                "upload_asset",
                "start_listener",
                "stop_listener",
                "cancel_listener",
                "start_generator",
                "stop_generator",
                "cancel_generator",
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
                f"/api/listener-templates/{_LISTENER_TEMPLATE_ID}",
                {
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
                await by_name["create_generator"].ainvoke(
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
                f"/api/agent-templates/{_AGENT_TEMPLATE_ID}",
                {
                    "options": {"callback_host": "10.0.0.2"},
                    "name": "gen-2",
                    "description": "",
                },
            )

            updated_g = json.loads(
                await by_name["update_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "parameters": {"callback_host": "10.0.0.3"},
                    }
                )
            )
            assert updated_g["parameters"] == {"callback_host": "10.0.0.3"}

            assert json.loads(
                await by_name["manage_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "start",
                    }
                )
            ) == {"start_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["manage_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "stop",
                    }
                )
            ) == {"stop_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["manage_generator"].ainvoke(
                    {
                        "server": "lab",
                        "agent_generator_id": _GENERATOR_ID,
                        "action": "cancel",
                    }
                )
            ) == {"cancel_requested": True, "agent_generator_id": _GENERATOR_ID}
            assert json.loads(
                await by_name["delete_generator"].ainvoke(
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
                    "update_generator",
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
            "  root: ws\n",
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
            assert {"download_resource", "upload_asset"} <= tool_names
            assert len(engine.tools) == 39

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
        "../../user-accounts/all",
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
                ("list_agent_tasks", {"server": "lab", "agent_id": bad_id}),
                ("get_task", {"server": "lab", "task_id": bad_id}),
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
                ("create_generator", {"server": "lab", "agent_template_id": bad_id}),
                ("get_generator", {"server": "lab", "agent_generator_id": bad_id}),
                ("update_generator", {"server": "lab", "agent_generator_id": bad_id}),
                ("delete_generator", {"server": "lab", "agent_generator_id": bad_id}),
                (
                    "manage_generator",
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
                    "manage_generator",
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
                    "manage_generator",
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
            password=server.password,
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
                    await api.delete_payload_by_resource_id(bad)
                assert isinstance(exc_info.value, RestAPIError)
                assert isinstance(exc_info.value, ValueError)
                with pytest.raises(
                    InvalidRestAPIPathParameterError, match="single path segment"
                ):
                    api.download_payload_by_resource_id(bad)
            assert fake.calls == []

            # Passing a UUID object (such as model.resource_id) continues to work.
            payload = await api.get_payload_by_resource_id(uuid.UUID(_PAYLOAD_ID))  # type: ignore[arg-type]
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
            app.router.add_get("/api/payloads/download/{resource_id}", self._dl)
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
            app.router.add_get("/api/payloads/download/{resource_id}", self._dl)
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
            app.router.add_get("/api/payloads/download/{resource_id}", self._dl)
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
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
        "[redacted]",
    ]
    assert opts["note"] == "Basic HTTP listener"
    assert opts["author"] == "ada"
    assert opts["monkey"] == "visible"
