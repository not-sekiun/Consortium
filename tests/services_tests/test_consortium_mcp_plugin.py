import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import httpx2
import pytest
from fastapi import FastAPI, Request
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.server.http import set_http_request

from consortium.components.plugins.consortium_mcp.plugin import _DeferredMCPApp
from consortium.framework._core.components.component_status import State
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginRequiresServerRestartError,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.objects.server_objects import ServerStatus
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server import Server
from consortium.server.server_middleware import check_if_remote_host_is_allowed
from consortium.server.server_services import build_server_services
from consortium.server.services.logging_service import LoggingService
from consortium.server.services.paths_service import PathsService


@pytest.mark.anyio
@pytest.mark.parametrize("policy", ["whitelist", "blacklist"])
async def test_internal_dispatch_preserves_each_callers_host(policy):
    allowed_client = ("203.0.113.10", 43210)
    denied_client = ("203.0.113.20", 54321)
    app = FastAPI()
    app.state.services = SimpleNamespace(
        server_config_service=SimpleNamespace(
            server_config=SimpleNamespace(
                remote_host_whitelist=[allowed_client[0]]
                if policy == "whitelist"
                else [],
                remote_host_blacklist=[denied_client[0]]
                if policy == "blacklist"
                else [],
            )
        )
    )
    app.middleware("http")(check_if_remote_host_is_allowed)

    @app.get("/client")
    async def get_client(request: Request):
        return {"client": request.scope["client"]}

    app_service = MagicMock()
    app_service.get_app.return_value = app
    deferred = _DeferredMCPApp(app_service=app_service)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=deferred._dispatch_api),
        base_url="http://test",
    ) as client:

        async def dispatch(address):
            with set_http_request(Request({"type": "http", "client": address})):
                return await client.get("/client")

        allowed, denied = await asyncio.gather(
            dispatch(address=allowed_client), dispatch(address=denied_client)
        )
    assert allowed.status_code == 200
    assert allowed.json() == {"client": list(allowed_client)}
    assert denied.status_code == 403


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("policy", "external_host"),
    [
        ("unrestricted", "203.0.113.10"),
        ("whitelist", "203.0.113.11"),
        ("blacklist", "203.0.113.12"),
    ],
)
async def test_consortium_mcp_plugin_end_to_end(tmp_path, policy, external_host):
    external_client = (external_host, 43210)
    # Keep all mutable server data separate from data/server.
    paths = PathsService(server_data_directory=tmp_path)
    paths.user_accounts_json_file.write_text(
        json.dumps(
            [
                {"username": "admin", "password": "admin", "role": "ADMIN"},
                {
                    "username": "spectator",
                    "password": "spectator",
                    "role": "SPECTATOR",
                },
            ]
        ),
        encoding="utf-8",
    )
    paths.role_permissions_json_file.write_text(
        json.dumps(
            {
                "ADMIN": [permission.value for permission in UserPermissions],
                "SPECTATOR": [UserPermissions.READ_SERVER_RELEASE.value],
            }
        ),
        encoding="utf-8",
    )
    paths._run_preflight_path_validations()
    services = build_server_services(
        logging_service=LoggingService(),
        paths_service=paths,
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            remote_host_whitelist=[external_client[0]] if policy == "whitelist" else [],
            remote_host_blacklist=["127.0.0.1"] if policy == "blacklist" else [],
            server_header=None,
        ),
    )
    services.authorization_service.load_server_role_permissions()
    services.user_accounts_service.load_framework_user_accounts()
    server = Server(
        services=services,
    )
    app = server._prepare_app()
    server._status = ServerStatus.RUNNING
    plugin_directory = (
        Path(__file__).resolve().parents[2]
        / "consortium/components/plugins/consortium_mcp"
    )
    try:
        plugin = await services.plugins_service.load_plugin_from_directory(
            directory=plugin_directory, ignore_enabled_flag=True
        )
        assert plugin.status.state in (State.STARTED, State.RUNNING)
        services.app_service.freeze()

        async with app.router.lifespan_context(app):
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app, client=external_client),
                base_url="http://test",
            ) as rest_client:
                for path in ("/mcp", "/mcp/"):
                    assert (await rest_client.post(path)).status_code == 401
                tokens = {}
                for username in ("admin", "spectator"):
                    response = await rest_client.post(
                        "/api/login", data={"username": username, "password": username}
                    )
                    assert response.status_code == 200, response.text
                    tokens[username] = response.json()["access_token"]

            if policy != "unrestricted":
                denied_host = "203.0.113.20" if policy == "whitelist" else "127.0.0.1"
                async with httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(
                        app=app, client=(denied_host, 54321)
                    ),
                    base_url="http://test",
                ) as denied_client:
                    response = await denied_client.post(
                        "/mcp",
                        headers={
                            "Authorization": f"Bearer {tokens['admin']}",
                            "X-Forwarded-For": external_client[0],
                        },
                    )
                    assert response.status_code == 403

            def httpx_client_factory(**kwargs):
                return httpx2.AsyncClient(
                    transport=httpx2.ASGITransport(app=app, client=external_client),
                    **kwargs,
                )

            def mcp_client(username, path):
                return Client(
                    transport=StreamableHttpTransport(
                        url=f"http://test{path}",
                        headers={"Authorization": f"Bearer {tokens[username]}"},
                        httpx_client_factory=httpx_client_factory,
                    ),
                    timeout=10,
                )

            async with (
                mcp_client(username="admin", path="/mcp") as admin,
                mcp_client(username="spectator", path="/mcp/") as spectator,
            ):
                tools = await admin.list_tools()
                tools_by_name = {tool.name: tool for tool in tools}
                tool_names = set(tools_by_name)
                assert len(tool_names) == len(tools)
                excluded_names = {
                    "login_to_server",
                    "logout_from_server",
                    "issue_websocket_ticket",
                    "upload_asset",
                    "download_asset_by_resource_id",
                    "download_artifact_by_resource_id",
                    "download_payload_by_resource_id",
                }
                renamed_operations = {
                    "create_listener_through_listener_template_by_listener_template_id": "create_listener_from_template",
                    "create_agent_generator_through_agent_template_by_agent_template_id": "create_agent_generator_from_template",
                }
                assert tool_names.isdisjoint(excluded_names)
                assert {
                    "get_server_release",
                    "get_all_user_accounts",
                    "logout_user_by_user_id",
                    "logout_user_account_by_user_account_id",
                    *renamed_operations.values(),
                } <= tool_names
                assert tool_names.isdisjoint(name[:56] for name in renamed_operations)
                for tool in tools:
                    assert re.fullmatch(r"[a-z][a-z0-9]*(?:_[a-z0-9]+)*", tool.name)
                    assert len(tool.name) <= 56
                    assert tool.description and tool.description.strip()
                    assert tool.description.isascii()
                    assert " " in tool.description
                    assert not tool.description.startswith("Executes ")

                expected_names = set()
                for path in app.openapi()["paths"].values():
                    for method, operation in path.items():
                        operation_id = operation["operationId"]
                        assert re.fullmatch(r"[a-z][a-z0-9_]*", operation_id)
                        for field in ("summary", "description"):
                            assert operation[field].strip()
                            assert operation[field].isascii()
                        if operation_id in excluded_names:
                            continue
                        name = renamed_operations.get(operation_id, operation_id)
                        expected_names.add(name)
                        tool = tools_by_name[name]
                        assert tool.description == operation["description"]
                        if method == "get":
                            assert tool.annotations is not None
                            assert tool.annotations.read_only_hint is True
                        if method == "delete" or name == "task_agent_by_agent_id":
                            assert tool.annotations is not None
                            assert tool.annotations.destructive_hint is True
                # Comparing full operation names also catches truncated word stubs.
                assert tool_names == expected_names

                async def check_release(client):
                    result = await client.call_tool(name="get_server_release")
                    release = services.release_service.release
                    assert result.structured_content["version"] == release.version
                    assert result.structured_content["codename"] == release.codename

                async def check_accounts(client, allowed):
                    result = await client.call_tool(
                        name="get_all_user_accounts", raise_on_error=False
                    )
                    assert result.is_error is not allowed
                    if allowed:
                        assert {account.username for account in result.data} == {
                            "admin",
                            "spectator",
                        }
                    else:
                        assert "403" in result.content[0].text

                await check_release(client=admin)
                await check_release(client=spectator)
                await check_accounts(client=admin, allowed=True)
                await check_accounts(client=spectator, allowed=False)
                await asyncio.gather(
                    *(
                        check_accounts(client=client, allowed=allowed)
                        for _ in range(3)
                        for client, allowed in ((admin, True), (spectator, False))
                    ),
                    check_release(client=admin),
                    check_release(client=spectator),
                )

            # Stopping the MCP plugin gates /mcp with 503; starting it re-opens /mcp.
            await services.plugins_service.stop_plugin_by_plugin_id(
                plugin_id=plugin.plugin_id, blocking=True
            )
            assert plugin.status.state == State.STOPPED
            async with httpx2.AsyncClient(
                transport=httpx2.ASGITransport(app=app, client=external_client),
                base_url="http://test",
            ) as rest_client:
                stopped_response = await rest_client.post(
                    "/mcp",
                    headers={"Authorization": f"Bearer {tokens['admin']}"},
                )
                assert stopped_response.status_code == 503

            await services.plugins_service.start_plugin_by_plugin_id(
                plugin_id=plugin.plugin_id, blocking=True
            )
            assert plugin.status.state == State.RUNNING
            async with mcp_client(username="admin", path="/mcp") as admin:
                await check_release(client=admin)

            with pytest.raises(PluginRequiresServerRestartError):
                await services.plugins_service.unload_plugin_by_plugin_id(
                    plugin_id=plugin.plugin_id
                )
    finally:
        await asyncio.wait_for(server._server_shutdown_procedure(), timeout=10)

    assert plugin.status.state == State.STOPPED
    assert server._status == ServerStatus.STOPPED
