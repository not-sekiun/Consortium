"""Listener and listener-template tools for Consortium servers."""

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
    summarize_listener,
    summarize_listener_template,
)


def build_listener_tools(servers: Servers) -> list[BaseTool]:
    """Return tools for inspecting and managing listeners and listener templates."""

    @risk(Risk.SAFE)
    @tool
    async def list_listeners(server: ServerArgument) -> str:
        """List all listeners on the Consortium server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            listeners = await rest_api.get_all_listeners()
            return [summarize_listener(listener=listener) for listener in listeners]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "listener_id",
            Risk.SAFE,
            lambda s, lid: f"It reads listener '{lid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def get_listener(
        server: ServerArgument,
        listener_id: str,
        limit: EventLogLimit = None,
        offset: EventLogOffset = None,
    ) -> str:
        """Return details, parameters, agents, and recent event log for one listener."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            listener = await rest_api.get_listener_by_listener_id(
                listener_id=listener_id,
                limit=limit,
                offset=offset,
            )
            return listener.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_id": listener_id},
        )

    @risk(Risk.SAFE)
    @tool
    async def list_listener_templates(server: ServerArgument) -> str:
        """List all available listener templates on the server (compact summaries)."""

        async def _op(rest_api: RestAPI) -> list[dict[str, Any]]:
            templates = await rest_api.get_all_listener_templates()
            return [
                summarize_listener_template(template=template) for template in templates
            ]

        return await run_api(servers=servers, server=server, operation=_op)

    @risk(
        classify_id_call(
            "listener_template_id",
            Risk.SAFE,
            lambda s, tid: f"It reads listener template '{tid}'{server_phrase(s)}.",
        )
    )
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

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_template_id": listener_template_id},
        )

    @risk(
        classify_id_call(
            "listener_template_id",
            Risk.RISKY,
            lambda s, tid: (
                f"It creates a listener from template '{tid}'{server_phrase(s)}."
            ),
        )
    )
    @tool
    async def create_listener(
        server: ServerArgument,
        listener_template_id: str,
        options: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Option values declared by the listener template, keyed by option "
                    "name. Call get_listener_template first to inspect required options."
                )
            ),
        ] = None,
        name: str | None = None,
        description: str = "",
    ) -> str:
        """Create a listener from a template in the INITIALIZED state (not started yet)."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            listener = await rest_api.create_listener_through_listener_template_by_listener_template_id(
                listener_template_id=listener_template_id,
                listener_template_option_values=options or {},
                name=name,
                description=description,
            )
            return listener.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_template_id": listener_template_id},
        )

    @risk(
        classify_id_call(
            "listener_id",
            Risk.RISKY,
            lambda s, lid: f"It updates listener '{lid}'{server_phrase(s)}.",
        )
    )
    @tool
    async def update_listener(
        server: ServerArgument,
        listener_id: str,
        name: str | None = None,
        description: str | None = None,
        parameters: Annotated[
            dict[str, Any] | None,
            Field(
                description=(
                    "Parameter values to update (listener must be stopped). "
                    "Omitted parameter keys keep their current values."
                )
            ),
        ] = None,
    ) -> str:
        """Update a listener's name, description, or parameters."""
        body = build_patch_payload(
            name=name, description=description, parameters=parameters
        )
        if not body:
            return error_json(
                "Provide at least one of 'name', 'description', or 'parameters' to update."
            )

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            listener = await rest_api.update_listener_by_listener_id(
                listener_id=listener_id,
                new_listener_attributes=body,
            )
            return listener.model_dump(mode="json")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_id": listener_id},
        )

    @risk(
        classify_id_call(
            "listener_id",
            Risk.RISKY,
            lambda s, lid: (
                f"It permanently deletes listener '{lid}'{server_phrase(s)}."
            ),
        )
    )
    @tool
    async def delete_listener(server: ServerArgument, listener_id: str) -> str:
        """Permanently delete a stopped listener from the server."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            await rest_api.delete_listener_by_listener_id(listener_id=listener_id)
            return {"deleted": True, "listener_id": listener_id}

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_id": listener_id},
        )

    @risk(classify_lifecycle_call("listener_id", "listener"))
    @tool
    async def manage_listener(
        server: ServerArgument,
        listener_id: str,
        action: Annotated[
            LifecycleAction,
            Field(
                description=(
                    "Lifecycle action: 'start' requests async startup (poll "
                    "get_listener to confirm RUNNING), 'stop' requests a graceful "
                    "stop, and 'cancel' aborts immediately."
                )
            ),
        ],
    ) -> str:
        """Start, gracefully stop, or immediately cancel a listener."""

        async def _op(rest_api: RestAPI) -> dict[str, Any]:
            if action == "start":
                listener = await rest_api.start_listener_by_listener_id(
                    listener_id=listener_id
                )
            elif action == "stop":
                listener = await rest_api.stop_listener_by_listener_id(
                    listener_id=listener_id
                )
            else:
                listener = await rest_api.cancel_listener_by_listener_id(
                    listener_id=listener_id
                )
            return listener.model_dump(mode="json")

        if action not in ("start", "stop", "cancel"):
            return error_json("'action' must be 'start', 'stop', or 'cancel'.")

        return await run_api(
            servers=servers,
            server=server,
            operation=_op,
            uuids={"listener_id": listener_id},
        )

    return [
        list_listeners,
        get_listener,
        list_listener_templates,
        get_listener_template,
        create_listener,
        update_listener,
        delete_listener,
        manage_listener,
    ]
