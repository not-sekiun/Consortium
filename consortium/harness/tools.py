"""Consortium server tools exposed to the harness agent: connecting to the servers, and
reading from them."""

import json
from collections.abc import Awaitable, Callable, Mapping
from typing import Annotated, Any, Literal

from langchain.tools import BaseTool, tool
from pydantic import Field

from consortium.api.exceptions import ConsortiumAPIError, RestAPIOperationError
from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.listener_models import ListenerModel
from consortium.api.models.listener_template_models import ListenerTemplateModel
from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.api.models.task_models import TaskModel
from consortium.api.rest import RestAPI
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Classification, Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers

type TaskStatusFilter = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED"]


# Every tool that reads from a server names it: with several connected, a default would
# let a call reach another server than the one its reviewer had in mind.
ServerArgument = Annotated[
    str, Field(description="The name of a connected server, as list_servers gives it.")
]


def build_consortium_tools(servers: Servers) -> list[BaseTool]:
    """Return the LangChain tools that connect to these servers and read from them."""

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
        """Connect to a Consortium server, so the other tools can read from it."""
        try:
            await servers.connect(name=server)
        except HarnessError as exc:
            return _error(message=str(exc))
        return f"Connected to {server}."

    @risk(Risk.SAFE)
    @tool
    async def disconnect_server(server: ServerArgument) -> str:
        """Disconnect from a Consortium server. The server itself keeps running."""
        try:
            await servers.disconnect(name=server)
        except HarnessError as exc:
            return _error(message=str(exc))
        return f"Disconnected from {server}."

    @risk(Risk.SAFE)
    @tool
    async def get_server_info(server: ServerArgument) -> str:
        """Return the Consortium server release and the authenticated operator's info."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            release = await rest_api.get_server_release()
            user = await rest_api.get_own_user_info()
            return {
                "release": release.model_dump(mode="json"),
                "user": {
                    "user_id": user.user_id,
                    "username": user.username,
                    "display_name": user.display_name,
                    "role": user.role.name,
                },
            }

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_agents(server: ServerArgument) -> str:
        """List all agents registered with the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            agents = await rest_api.get_all_agents()
            return [_summarize_agent(agent=agent) for agent in agents]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_agent(server: ServerArgument, agent_id: str) -> str:
        """Return full details for one agent, including capabilities and agent data."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            agent = await rest_api.get_agent_by_agent_id(agent_id=agent_id)
            return agent.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_agent_tasks(
        server: ServerArgument,
        agent_id: str | None = None,
        status: TaskStatusFilter | None = None,
    ) -> str:
        """List agent tasks (compact summaries), optionally filtered by agent_id or status."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            tasks = await rest_api.get_all_agent_tasks(
                agent_id=agent_id,
                status=status,
            )
            return [_summarize_task(task=task) for task in tasks]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_task(
        server: ServerArgument,
        task_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> str:
        """Return full details and event log entries for one task."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            task = await rest_api.get_agent_task_by_task_id(
                task_id=task_id,
                limit=limit,
                offset=offset,
            )
            return task.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_listeners(server: ServerArgument) -> str:
        """List all listeners on the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            listeners = await rest_api.get_all_listeners()
            return [_summarize_listener(listener=listener) for listener in listeners]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_listener(
        server: ServerArgument,
        listener_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> str:
        """Return full details, parameters, connected agents, and event log for one listener."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            listener = await rest_api.get_listener_by_listener_id(
                listener_id=listener_id,
                limit=limit,
                offset=offset,
            )
            return listener.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_listener_templates(server: ServerArgument) -> str:
        """List all available listener templates on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            templates = await rest_api.get_all_listener_templates()
            return [
                _summarize_listener_template(template=template)
                for template in templates
            ]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_listener_template(
        server: ServerArgument, listener_template_id: str
    ) -> str:
        """Return full details and configurable options for one listener template."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            template = await rest_api.get_listener_template_by_listener_template_id(
                listener_template_id=listener_template_id
            )
            return template.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_agent_templates(server: ServerArgument) -> str:
        """List all available agent templates on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            templates = await rest_api.get_all_agent_templates()
            return [
                _summarize_agent_template(template=template) for template in templates
            ]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_agent_template(server: ServerArgument, agent_template_id: str) -> str:
        """Return full details, options, and capabilities for one agent template."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            template = await rest_api.get_agent_template_by_agent_template_id(
                agent_template_id=agent_template_id
            )
            return template.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_generators(server: ServerArgument) -> str:
        """List all agent generators on the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            generators = await rest_api.get_all_agent_generators()
            return [
                _summarize_generator(generator=generator) for generator in generators
            ]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def get_generator(
        server: ServerArgument,
        agent_generator_id: str,
        limit: int | None = None,
        offset: int | None = None,
    ) -> str:
        """Return full details, build steps, parameters, and event log for one generator."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            generator = await rest_api.get_agent_generator_by_agent_generator_id(
                agent_generator_id=agent_generator_id,
                limit=limit,
                offset=offset,
            )
            return generator.model_dump(mode="json")

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_payloads(server: ServerArgument) -> str:
        """List all generated payloads stored on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            payloads = await rest_api.get_all_payloads()
            return [_summarize_payload(payload=payload) for payload in payloads]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_artifacts(server: ServerArgument) -> str:
        """List all artifacts collected from agents (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            artifacts = await rest_api.get_all_artifacts()
            return [_summarize_artifact(artifact=artifact) for artifact in artifacts]

        return await _run_read(servers=servers, server=server, operation=_op)

    @risk(Risk.SAFE)
    @tool
    async def list_assets(server: ServerArgument) -> str:
        """List all operator assets hosted on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            assets = await rest_api.get_all_assets()
            return [_summarize_asset(asset=asset) for asset in assets]

        return await _run_read(servers=servers, server=server, operation=_op)

    return [
        list_servers,
        connect_server,
        disconnect_server,
        get_server_info,
        list_agents,
        get_agent,
        list_agent_tasks,
        get_task,
        list_listeners,
        get_listener,
        list_listener_templates,
        get_listener_template,
        list_agent_templates,
        get_agent_template,
        list_generators,
        get_generator,
        list_payloads,
        list_artifacts,
        list_assets,
    ]


async def _run_read(
    servers: Servers,
    server: str,
    operation: Callable[[RestAPI], Awaitable[Any]],
) -> str:
    try:
        async with servers.session(name=server).rest_api() as rest_api:
            result = await operation(rest_api)
    except RestAPIOperationError as exc:
        return json.dumps(
            {
                "error": {
                    "status_code": exc.status_code,
                    "code": exc.code,
                    "message": exc.message,
                    "detail": exc.detail,
                }
            },
            indent=2,
            default=str,
        )
    # Transport errors name the host and username, never the password.
    except (ConsortiumAPIError, HarnessError) as exc:
        return _error(message=str(exc))
    return json.dumps(result, indent=2, default=str)


def _error(message: str) -> str:
    return json.dumps({"error": {"message": message}}, indent=2)


def _summarize_agent(agent: AgentModel) -> dict[str, Any]:
    return {
        "agent_id": agent.agent_id,
        "name": agent.name,
        "description": agent.description,
        "agent_type": agent.agent_type.name,
        "status": agent.status.value,
        "user": agent.user,
        "is_admin": agent.is_admin,
        "os": agent.os,
        "version": agent.version,
        "arch": agent.arch,
        "hostname": agent.hostname,
        "remote_ip": agent.remote_ip,
        "local_ip": agent.local_ip,
        "connected_listener": (
            None
            if agent.connected_listener is None
            else agent.connected_listener.model_dump(mode="json")
        ),
        "datetime_last_checked_in": agent.datetime_last_checked_in,
    }


def _summarize_task(task: TaskModel) -> dict[str, Any]:
    return {
        "task_id": str(task.task_id),
        "agent_id": str(task.agent_id),
        "command": task.command,
        "arguments": task.arguments,
        "status": task.status.model_dump(mode="json"),
        "datetime_created": task.datetime_created.isoformat(),
        "datetime_started": (
            None if task.datetime_started is None else task.datetime_started.isoformat()
        ),
        "datetime_completed": (
            None
            if task.datetime_completed is None
            else task.datetime_completed.isoformat()
        ),
        "event_log_entries_count": task.event_log.total_count,
    }


def _summarize_listener(listener: ListenerModel) -> dict[str, Any]:
    return {
        "listener_id": listener.listener_id,
        "name": listener.name,
        "description": listener.description,
        "endpoint": listener.endpoint,
        "listener_type": listener.listener_type.name,
        "status": listener.status.model_dump(mode="json"),
        "connected_agents_count": len(listener.connected_agents),
        "datetime_created": listener.datetime_created,
    }


def _summarize_listener_template(template: ListenerTemplateModel) -> dict[str, Any]:
    return {
        "listener_template_id": template.listener_template_id,
        "label": template.label,
        "name": template.name,
        "description": template.description,
        "version": template.version,
        "listener_type": template.listener_type.name,
    }


def _summarize_agent_template(template: AgentTemplateModel) -> dict[str, Any]:
    return {
        "agent_template_id": template.agent_template_id,
        "label": template.label,
        "name": template.name,
        "description": template.description,
        "version": template.version,
        "agent_type": template.agent_type.name,
        "compatible_listener_types": sorted(template.compatible_listener_types),
    }


def _summarize_generator(generator: AgentGeneratorModel) -> dict[str, Any]:
    return {
        "agent_generator_id": generator.agent_generator_id,
        "name": generator.name,
        "description": generator.description,
        "agent_type": generator.agent_type.name,
        "compatible_listener_types": sorted(generator.compatible_listener_types),
        "status": generator.status.model_dump(mode="json"),
        "datetime_created": generator.datetime_created,
    }


def _summarize_payload(payload: PayloadModel) -> dict[str, Any]:
    return {
        "resource_id": str(payload.resource_id),
        "name": payload.name,
        "description": payload.description,
        "size": payload.size,
        "exists_on_disk": payload.exists_on_disk,
        "md5_checksum": payload.md5_checksum,
        "datetime_created": payload.datetime_created.isoformat(),
        "agent_template": payload.data.agent_template.model_dump(mode="json"),
    }


def _summarize_artifact(artifact: ArtifactModel) -> dict[str, Any]:
    return {
        "resource_id": str(artifact.resource_id),
        "name": artifact.name,
        "description": artifact.description,
        "size": artifact.size,
        "exists_on_disk": artifact.exists_on_disk,
        "md5_checksum": artifact.md5_checksum,
        "datetime_created": artifact.datetime_created.isoformat(),
        "agent": (
            None
            if artifact.data.agent is None
            else artifact.data.agent.model_dump(mode="json")
        ),
    }


def _summarize_asset(asset: AssetModel) -> dict[str, Any]:
    return {
        "resource_id": str(asset.resource_id),
        "name": asset.name,
        "description": asset.description,
        "size": asset.size,
        "exists_on_disk": asset.exists_on_disk,
        "md5_checksum": asset.md5_checksum,
        "datetime_created": asset.datetime_created.isoformat(),
        "user_account": (
            None
            if asset.data.user_account is None
            else asset.data.user_account.model_dump(mode="json")
        ),
    }
