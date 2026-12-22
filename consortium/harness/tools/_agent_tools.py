"""Agent and task inspection/management tools for Consortium servers."""

from typing import Any, Literal

from langchain.tools import BaseTool, tool

from consortium.api.rest import RestAPI
from consortium.harness.permissions.policy import Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._consortium_helpers import (
    EventLogLimit,
    ServerArgument,
    build_patch_payload,
    classify_id_call,
    error_json,
    run_api,
    server_phrase,
    summarize_agent,
    summarize_task,
)

type TaskStatusFilter = Literal["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "ERRORED"]


def build_agent_tools(servers: Servers) -> list[BaseTool]:
    """Return tools for inspecting and managing agents, and inspecting agent tasks."""

    @risk(Risk.SAFE)
    @tool
    async def list_agents(server: ServerArgument) -> str:
        """List all agents registered with the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            agents = await rest_api.get_all_agents()
            return [summarize_agent(agent=agent) for agent in agents]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "agent_id",
            Risk.SAFE,
            lambda s, aid: f"It reads agent '{aid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_agent(server: ServerArgument, agent_id: str) -> str:
        """Return full details for one agent, including capabilities and agent data."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            agent = await rest_api.get_agent_by_agent_id(agent_id=agent_id)
            return agent.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.RISKY,
            lambda s, aid: f"It updates agent '{aid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def update_agent(
        server: ServerArgument,
        agent_id: str,
        name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Update the name or description of a registered agent."""
        body = build_patch_payload(name=name, description=description)
        if not body:
            return error_json(
                "Provide at least one of 'name' or 'description' to update."
            )

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            agent = await rest_api.update_agent_by_agent_id(
                agent_id=agent_id,
                new_agent_attributes=body,
            )
            return agent.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.RISKY,
            lambda s, aid: (
                f"It permanently removes agent '{aid}'{server_phrase(s)} and marks "
                "its queued or running tasks errored."
            ),
        )
    )
    @tool
    async def delete_agent(server: ServerArgument, agent_id: str) -> str:
        """Remove an agent from the server (marks any queued or running tasks errored)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            await rest_api.delete_agent_by_agent_id(agent_id=agent_id)
            return {"deleted": True, "agent_id": agent_id}

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "agent_id",
            Risk.SAFE,
            lambda s, aid: f"It lists agent tasks{server_phrase(s)}.",
            optional=True,
        )
    )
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
            return [summarize_task(task=task) for task in tasks]

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_id": agent_id},
        )

    @risk(
        classify_id_call(
            "task_id",
            Risk.SAFE,
            lambda s, tid: f"It reads task '{tid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_task(
        server: ServerArgument,
        task_id: str,
        limit: EventLogLimit | None = None,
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

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"task_id": task_id},
        )

    return [
        list_agents,
        get_agent,
        update_agent,
        delete_agent,
        list_agent_tasks,
        get_task,
    ]
