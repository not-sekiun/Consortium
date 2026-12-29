"""The tool that finds out what a name or an ID refers to."""

import asyncio
import difflib
from collections.abc import Awaitable, Callable
from typing import Annotated, Any

from langchain.tools import BaseTool, tool
from langchain_core.tools import ToolException
from pydantic import Field

from consortium.api.exceptions import ConsortiumAPIError
from consortium.api.rest import RestAPI
from consortium.harness.exceptions import HarnessError
from consortium.harness.permissions.policy import Risk
from consortium.harness.permissions.tagging import risk
from consortium.harness.servers import Servers
from consortium.harness.tools._consortium_helpers import format_result

_MAX_SIMILAR = 5
_MAX_HOSTNAMES = 50
# Shorter beginnings of an ID match by chance.
_MIN_ID_PREFIX = 4

# What can be searched: the kind, how to list it, its ID field, and the fields people name it by.
_KINDS: list[tuple[str, Callable[[RestAPI], Awaitable[Any]], str, tuple[str, ...]]] = [
    ("agent", lambda api: api.get_all_agents(), "agent_id", ("hostname", "name")),
    ("listener", lambda api: api.get_all_listeners(), "listener_id", ("name",)),
    (
        "agent generator",
        lambda api: api.get_all_agent_generators(),
        "agent_generator_id",
        ("name",),
    ),
    (
        "agent template",
        lambda api: api.get_all_agent_templates(),
        "agent_template_id",
        ("label", "name"),
    ),
    (
        "listener template",
        lambda api: api.get_all_listener_templates(),
        "listener_template_id",
        ("label", "name"),
    ),
    ("task", lambda api: api.get_all_tasks(), "task_id", ()),
    ("stage", lambda api: api.get_all_stages(), "stage_id", ("key", "name")),
    ("asset", lambda api: api.get_all_assets(), "resource_id", ("name",)),
    ("artifact", lambda api: api.get_all_artifacts(), "resource_id", ("name",)),
    ("payload", lambda api: api.get_all_payloads(), "resource_id", ("name",)),
]


def build_find_tool(servers: Servers) -> BaseTool:
    """Return the tool that looks a name or an ID up on every connected server."""

    @risk(Risk.SAFE)
    @tool
    async def find(
        identifier: Annotated[
            str,
            Field(
                description="A hostname, name, label, or full or shortened ID, on its own."
            ),
        ],
    ) -> str:
        """Find out what a name or ID refers to, on all connected servers at once.

        Use it first whenever the operator names something, such as a host. It searches
        agents (by hostname too), listeners, generators, templates, tasks, stages,
        assets, artifacts and payloads, and says so if nothing has that name.
        """
        wanted = identifier.strip().lower()
        if not wanted:
            raise ToolException("The identifier is empty.")
        found: list[dict[str, Any]] = []
        others: dict[str, dict[str, Any]] = {}
        not_searched: list[str] = []

        async def search(server: str, kind: Any) -> None:
            label, list_all, id_field, name_fields = kind
            try:
                async with servers.session(name=server).rest_api() as rest_api:
                    items = await list_all(rest_api)
            except ConsortiumAPIError, HarnessError:
                not_searched.append(f"{label}s on {server}")
                return
            for item in items:
                item_id = str(getattr(item, id_field))
                names = {f: getattr(item, f) for f in name_fields if getattr(item, f)}
                entry = {"kind": label, "server": server, id_field: item_id, **names}
                if wanted in {
                    item_id.lower(),
                    *(n.lower() for n in names.values()),
                } or (
                    len(wanted) >= _MIN_ID_PREFIX and item_id.lower().startswith(wanted)
                ):
                    found.append(entry)
                others.update({name.lower(): entry for name in names.values()})

        names = servers.open_names
        await asyncio.gather(
            *(search(server=server, kind=kind) for server in names for kind in _KINDS)
        )
        result: dict[str, Any] = {"found": found}
        if not found:
            result["message"] = (
                f"'{identifier}' does not exist. All connected servers "
                f"({', '.join(names) or 'none'}) were searched, and nothing there has "
                "that name or ID. Do not use something else in its place: tell the "
                "operator that it was not found."
            )
            hostnames = sorted(
                {e["hostname"] for e in others.values() if "hostname" in e}
            )
            result["all_agent_hostnames"] = hostnames[:_MAX_HOSTNAMES]
            if len(hostnames) > _MAX_HOSTNAMES:
                result["more_hostnames"] = len(hostnames) - _MAX_HOSTNAMES
            similar = difflib.get_close_matches(wanted, others, _MAX_SIMILAR, 0.75)
            if similar:
                result["similar_but_different"] = [others[name] for name in similar]
        if not_searched:
            result["could_not_search"] = sorted(not_searched)
            if not found:
                result["message"] = (
                    f"'{identifier}' was not found, but not everything could be searched."
                )
        return format_result(result)

    return find
