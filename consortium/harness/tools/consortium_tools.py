"""Consortium server tools exposed to the harness agent."""

import json
from collections.abc import Mapping
from typing import Annotated, Any

from langchain.tools import BaseTool, tool
from pydantic import Field

from consortium.api.rest import RestAPI
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.capability import CapabilityResolver
from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._agent_generator_tools import build_agent_generator_tools
from consortium.harness.tools._agent_tools import build_agent_tools
from consortium.harness.tools._consortium_helpers import (
    ServerArgument,
    error_json,
    run_api,
)
from consortium.harness.tools._find_tool import build_find_tool
from consortium.harness.tools._listener_tools import build_listener_tools
from consortium.harness.tools._repository_tools import build_repository_tools
from consortium.harness.tools._staging_tools import build_staging_tools
from consortium.harness.tools.file_tools import Workspace


def build_consortium_tools(
    servers: Servers,
    workspace: Workspace | None = None,
    *,
    capability_resolver: CapabilityResolver | None = None,
) -> list[BaseTool]:
    """Return the LangChain tools that connect to and interact with Consortium servers."""

    @risk(Risk.SAFE)
    @tool
    async def list_servers() -> str:
        """List the Consortium servers by name, and whether each is connected."""
        # One that logs in with its next request needs no connect_server, nor approval.
        connected = servers.open_names
        return json.dumps(
            [
                {"name": name, "connected": name in connected}
                for name in servers.configs
            ],
            indent=2,
        )

    # The reviewer is shown where the name leads and as whom, which the model is not.
    def classify_connect(args: Mapping[str, Any]) -> Classification:
        name = args.get("server")
        config = servers.configs.get(name) if isinstance(name, str) else None
        if config is None:
            return Classification(Risk.FORBIDDEN, "There is no server with that name.")
        return Classification(
            Risk.RISKY,
            f"It logs in to {config.remote_host}:{config.remote_port} as "
            f"{config.username!r}.",
        )

    @risk(classify_connect)
    @tool
    async def connect_server(
        server: Annotated[
            str, Field(description="The name of a server, as list_servers gives it.")
        ],
    ) -> str:
        """Connect to a Consortium server so the other tools can use it."""
        try:
            await servers.connect(name=server)
        except HarnessError as exc:
            return error_json(message=str(exc))
        return f"Connected to {server}."

    @risk(Risk.SAFE)
    @tool
    async def disconnect_server(server: ServerArgument) -> str:
        """Disconnect from a Consortium server. The server itself keeps running."""
        try:
            await servers.disconnect(name=server)
        except HarnessError as exc:
            return error_json(message=str(exc))
        return f"Disconnected from {server}."

    @risk(Risk.SAFE)
    @tool
    async def get_server_info(server: ServerArgument) -> str:
        """Return the Consortium server release and the authenticated operator's info."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            release = await rest_api.get_server_release()
            user = await rest_api.get_own_user()
            return {
                "release": release.model_dump(mode="json"),
                "user": {
                    "user_id": user.user_id,
                    "username": user.username,
                    "display_name": user.display_name,
                    "role": user.role.name,
                },
            }

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_server_config(server: ServerArgument) -> str:
        """Return the Consortium server's active configuration (database passwords redacted)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            config = await rest_api.get_server_config()
            return config.model_dump(mode="json")

        return await run_api(servers=servers, server=server, operation=_op)

    return [
        list_servers,
        build_find_tool(servers=servers),
        connect_server,
        disconnect_server,
        get_server_info,
        get_server_config,
        *build_agent_tools(servers=servers, capability_resolver=capability_resolver),
        *build_listener_tools(servers=servers),
        *build_agent_generator_tools(servers=servers),
        *build_repository_tools(servers=servers, workspace=workspace),
        *build_staging_tools(servers=servers),
    ]
