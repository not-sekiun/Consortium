from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import httpx2
from fastmcp import FastMCP
from fastmcp.server.dependencies import get_http_headers, get_http_request
from fastmcp.server.providers.openapi import MCPType, RouteMap
from fastmcp.tools import Tool
from fastmcp.utilities.components import FastMCPComponent
from fastmcp.utilities.openapi import HTTPRoute
from mcp.types import ToolAnnotations
from starlette.types import Receive, Scope, Send

from consortium.framework.plugins import BasePlugin
from consortium.server.services.extension_app_service import ExtensionAppService


async def _forward_authorization(request: httpx2.Request) -> None:
    # Read the current MCP request, never shared client headers.
    headers = get_http_headers(include={"authorization"})
    request.headers["Authorization"] = headers["authorization"]


def _annotate_tool(route: HTTPRoute, component: FastMCPComponent) -> None:
    if not isinstance(component, Tool):
        return
    if route.method == "GET":
        component.annotations = ToolAnnotations(read_only_hint=True)
    elif route.method == "DELETE" or route.operation_id == "task_agent_by_agent_id":
        component.annotations = ToolAnnotations(destructive_hint=True)


class _DeferredMCPApp:
    def __init__(self, app_service: ExtensionAppService) -> None:
        self.app_service = app_service

    async def _dispatch_api(self, scope: Scope, receive: Receive, send: Send) -> None:
        # ASGITransport defaults to loopback; host policy must see the MCP caller.
        scope["client"] = get_http_request().scope["client"]
        await self.app_service.get_app()(scope, receive, send)

    @asynccontextmanager
    async def lifespan(self, mounted_app: _DeferredMCPApp) -> AsyncGenerator[None]:
        # AppService enters this after freeze, when parent OpenAPI is final.
        parent_app = self.app_service.get_app()
        client = httpx2.AsyncClient(
            transport=httpx2.ASGITransport(app=self._dispatch_api),
            base_url="http://fastapi",
            event_hooks={"request": [_forward_authorization]},
        )
        mcp = FastMCP.from_openapi(
            openapi_spec=parent_app.openapi(),
            client=client,
            name="consortium-mcp",
            route_maps=[
                RouteMap(
                    methods=["POST"],
                    pattern=r"^/api/(?:login|logout|ws/ticket)$",
                    mcp_type=MCPType.EXCLUDE,
                ),
                RouteMap(
                    methods=["POST"],
                    pattern=r"^/api/assets/upload$",
                    mcp_type=MCPType.EXCLUDE,
                ),
                RouteMap(
                    methods=["GET"],
                    pattern=r"^/api/(?:assets|artifacts|payloads)/download/\{resource_id\}$",
                    mcp_type=MCPType.EXCLUDE,
                ),
            ],
            # FastMCP's OpenAPI provider hard-truncates generated tool names at 56
            # characters (leaving headroom under LLM APIs' 64-character tool-name limit
            # for host prefixes and collision suffixes). Map any longer operationId to a
            # concise alias here so it is not silently chopped mid-word.
            mcp_names={
                "create_listener_through_listener_template_by_listener_template_id": "create_listener_from_template",
                "create_agent_generator_through_agent_template_by_agent_template_id": "create_agent_generator_from_template",
            },
            mcp_component_fn=_annotate_tool,
            forward_client_headers=False,
        )
        self._mcp_http_app = mcp.http_app(path="/")
        async with client, self._mcp_http_app.lifespan(self._mcp_http_app):
            yield

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._mcp_http_app(scope, receive, send)


class Plugin(BasePlugin):
    label = "consortium.plugins.consortium_mcp"
    name = "Consortium MCP"
    description = (
        "Exposes Consortium REST operations through an authenticated MCP endpoint."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Sekiun (github.com/not-sekiun)"}
    autostart = True

    async def on_setup(self) -> None:
        app = _DeferredMCPApp(app_service=self.services.extension_app_service)
        self.services.extension_app_service.mount(
            path="/mcp", app=app, auth="required", lifespan=app.lifespan
        )

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_stopped(self) -> None:
        self.event_logger.info(message="Consortium MCP plugin stopped.")
