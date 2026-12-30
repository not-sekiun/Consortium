"""The tool that finds out what a name or an ID refers to."""

import asyncio
import difflib
import re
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
# What can be the start of an ID. Shorter ones match by chance.
_ID_PREFIX_PATTERN = re.compile(r"[0-9a-f][0-9a-f-]{3,35}")

# What can be searched: the kind, how to list it, its ID field, and the fields people name it by,
# which the server's own search covers.
_KINDS: list[tuple[str, Callable[..., Awaitable[Any]], str, tuple[str, ...]]] = [
    ("agent", RestAPI.get_all_agents, "agent_id", ("hostname", "name")),
    ("listener", RestAPI.get_all_listeners, "listener_id", ("name",)),
    (
        "agent generator",
        RestAPI.get_all_agent_generators,
        "agent_generator_id",
        ("name",),
    ),
    (
        "agent template",
        RestAPI.get_all_agent_templates,
        "agent_template_id",
        ("label", "name"),
    ),
    (
        "listener template",
        RestAPI.get_all_listener_templates,
        "listener_template_id",
        ("label", "name"),
    ),
    ("task", RestAPI.get_all_tasks, "task_id", ()),
    ("stage", RestAPI.get_all_stages, "stage_id", ("key", "name")),
    ("asset", RestAPI.get_all_assets, "resource_id", ("name",)),
    ("artifact", RestAPI.get_all_artifacts, "resource_id", ("name",)),
    ("payload", RestAPI.get_all_payloads, "resource_id", ("name",)),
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
        not_searched: set[str] = set()

        def describe(server: str, kind: Any, item: Any) -> dict[str, Any]:
            label, _, id_field, name_fields = kind
            names = {f: getattr(item, f) for f in name_fields if getattr(item, f)}
            return {
                "kind": label,
                "server": server,
                id_field: str(getattr(item, id_field)),
                **names,
            }

        async def search(server: str, kind: Any) -> None:
            label, list_all, _, name_fields = kind
            by_id, by_text = [], []
            try:
                async with servers.session(name=server).rest_api() as rest_api:
                    if _ID_PREFIX_PATTERN.fullmatch(wanted):
                        by_id = await list_all(rest_api, id_prefix=wanted)
                    if name_fields:
                        by_text = await list_all(rest_api, search=wanted)
            except ConsortiumAPIError, HarnessError:
                not_searched.add(f"{label}s on {server}")
                return
            found.extend(describe(server=server, kind=kind, item=i) for i in by_id)
            # The server also finds the text inside a longer name or a description.
            for item in by_text:
                entry = describe(server=server, kind=kind, item=item)
                names = {entry[f].lower() for f in name_fields if f in entry}
                if wanted in names and entry not in found:
                    found.append(entry)

        async def collect_names(server: str, kind: Any) -> None:
            label, list_all, _, name_fields = kind
            try:
                async with servers.session(name=server).rest_api() as rest_api:
                    items = await list_all(rest_api)
            except ConsortiumAPIError, HarnessError:
                not_searched.add(f"{label}s on {server}")
                return
            for item in items:
                entry = describe(server=server, kind=kind, item=item)
                others.update(
                    {entry[f].lower(): entry for f in name_fields if f in entry}
                )

        names = servers.open_names
        await asyncio.gather(
            *(search(server=server, kind=kind) for server in names for kind in _KINDS)
        )
        result: dict[str, Any] = {"found": found}
        if not found:
            # Only now are whole lists needed, to suggest names that are similar.
            await asyncio.gather(
                *(
                    collect_names(server=server, kind=kind)
                    for server in names
                    for kind in _KINDS
                    if kind[3]
                )
            )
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
