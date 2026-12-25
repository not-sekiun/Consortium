"""Agent template and agent generator tools for Consortium servers."""

from typing import Annotated, Any

from langchain.tools import BaseTool, tool
from pydantic import Field

from consortium.api.rest import RestAPI
from consortium.harness.permissions.policy import Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._consortium_helpers import (
    EventLogLimit,
    EventLogOffset,
    LifecycleAction,
    ServerArgument,
    build_patch_payload,
    classify_id_call,
    classify_lifecycle_call,
    error_json,
    run_api,
    server_phrase,
    summarize_agent_template,
    summarize_generator,
)


def build_generator_tools(servers: Servers) -> list[BaseTool]:
    """Return tools for inspecting and managing agent templates and generators."""

    @risk(Risk.SAFE)
    @tool
    async def list_agent_templates(server: ServerArgument) -> str:
        """List all available agent templates on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            templates = await rest_api.get_all_agent_templates()
            return [
                summarize_agent_template(template=template) for template in templates
            ]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "agent_template_id",
            Risk.SAFE,
            lambda s, tid: f"It reads agent template '{tid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_agent_template(server: ServerArgument, agent_template_id: str) -> str:
        """Return full details and configurable options for one agent template."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            template = await rest_api.get_agent_template_by_agent_template_id(
                agent_template_id=agent_template_id
            )
            return template.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_template_id": agent_template_id},
        )

    @risk(Risk.SAFE)
    @tool
    async def list_generators(server: ServerArgument) -> str:
        """List all agent generators on the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            generators = await rest_api.get_all_agent_generators()
            return [
                summarize_generator(generator=generator) for generator in generators
            ]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "agent_generator_id",
            Risk.SAFE,
            lambda s, gid: f"It reads agent generator '{gid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_generator(
        server: ServerArgument,
        agent_generator_id: str,
        limit: EventLogLimit = None,
        offset: EventLogOffset = None,
    ) -> str:
        """Return details, build steps, parameters, and recent event log for one generator."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            generator = await rest_api.get_agent_generator_by_agent_generator_id(
                agent_generator_id=agent_generator_id,
                limit=limit,
                offset=offset,
            )
            return generator.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_generator_id": agent_generator_id},
        )

    @risk(
        classify_id_call(
            "agent_template_id",
            Risk.RISKY,
            lambda s, tid: (
                f"It creates an agent generator from template '{tid}'{server_phrase(s)}."
            ),
        )
    )
    @tool
    async def create_generator(
        server: ServerArgument,
        agent_template_id: str,
        options: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Option values declared by the agent template, keyed by option "
                    "name. Call get_agent_template first to inspect required options."
                )
            ),
        ] = None,
        name: str | None = None,
        description: str = "",
    ) -> str:
        """Create an agent generator from a template in the INITIALIZED state (not started yet)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            generator = await rest_api.create_agent_generator_through_agent_template_by_agent_template_id(
                agent_template_id=agent_template_id,
                agent_template_option_values=options or {},
                name=name,
                description=description,
            )
            return generator.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_template_id": agent_template_id},
        )

    @risk(
        classify_id_call(
            "agent_generator_id",
            Risk.RISKY,
            lambda s, gid: f"It updates agent generator '{gid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def update_generator(
        server: ServerArgument,
        agent_generator_id: str,
        name: str | None = None,
        description: str | None = None,
        parameters: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Parameter values to update (generator must be stopped). "
                    "Omitted parameter keys keep their current values."
                )
            ),
        ] = None,
    ) -> str:
        """Update an agent generator's name, description, or parameters."""
        body = build_patch_payload(
            name=name, description=description, parameters=parameters
        )
        if not body:
            return error_json(
                "Provide at least one of 'name', 'description', or 'parameters' to update."
            )

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            generator = await rest_api.update_agent_generator_by_agent_generator_id(
                agent_generator_id=agent_generator_id,
                new_agent_generator_attributes=body,
            )
            return generator.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_generator_id": agent_generator_id},
        )

    @risk(
        classify_id_call(
            "agent_generator_id",
            Risk.RISKY,
            lambda s, gid: (
                f"It permanently deletes agent generator '{gid}'{server_phrase(s)}."
            ),
        )
    )
    @tool
    async def delete_generator(server: ServerArgument, agent_generator_id: str) -> str:
        """Permanently delete a stopped agent generator from the server."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            await rest_api.delete_agent_generator_by_agent_generator_id(
                agent_generator_id=agent_generator_id
            )
            return {"deleted": True, "agent_generator_id": agent_generator_id}

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_generator_id": agent_generator_id},
        )

    @risk(classify_lifecycle_call("agent_generator_id", "agent generator"))
    @tool
    async def manage_generator(
        server: ServerArgument,
        agent_generator_id: str,
        action: Annotated[
            LifecycleAction,
            Field(
                description=(
                    "Lifecycle action: 'start' requests async build startup (poll "
                    "get_generator for progress), 'stop' requests a graceful stop, "
                    "and 'cancel' aborts immediately."
                )
            ),
        ],
    ) -> str:
        """Start, gracefully stop, or immediately cancel an agent generator."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            if action == "start":
                await rest_api.start_agent_generator_by_agent_generator_id(
                    agent_generator_id=agent_generator_id
                )
                return {
                    "start_requested": True,
                    "agent_generator_id": agent_generator_id,
                }
            if action == "stop":
                await rest_api.stop_agent_generator_by_agent_generator_id(
                    agent_generator_id=agent_generator_id
                )
                return {
                    "stop_requested": True,
                    "agent_generator_id": agent_generator_id,
                }
            await rest_api.cancel_agent_generator_by_agent_generator_id(
                agent_generator_id=agent_generator_id
            )
            return {
                "cancel_requested": True,
                "agent_generator_id": agent_generator_id,
            }

        if action not in ("start", "stop", "cancel"):
            return error_json("'action' must be 'start', 'stop', or 'cancel'.")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"agent_generator_id": agent_generator_id},
        )

    return [
        list_agent_templates,
        get_agent_template,
        list_generators,
        get_generator,
        create_generator,
        update_generator,
        delete_generator,
        manage_generator,
    ]
