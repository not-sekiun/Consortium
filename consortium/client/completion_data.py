import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from consortium.client.client_websockets_events_api import EventHandler
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutions,
)


@dataclass(frozen=True)
class _Collection:
    identifier: str
    fetch_method: str
    resolution: Autocomplete
    events: tuple[str, ...] = ()
    parameter_resolution: Autocomplete | None = None


_COLLECTIONS = {
    "assets": _Collection(
        "resource_id",
        "get_all_assets",
        Autocomplete.ASSET_ID,
        ("ASSET_CREATED", "ASSET_UPDATED", "ASSET_DELETED"),
    ),
    "artifacts": _Collection(
        "resource_id",
        "get_all_artifacts",
        Autocomplete.ARTIFACT_ID,
        ("ARTIFACT_CREATED", "ARTIFACT_UPDATED", "ARTIFACT_DELETED"),
    ),
    "payloads": _Collection(
        "resource_id",
        "get_all_payloads",
        Autocomplete.PAYLOAD_ID,
        ("PAYLOAD_CREATED", "PAYLOAD_UPDATED", "PAYLOAD_DELETED"),
    ),
    "agents": _Collection(
        "agent_id",
        "get_all_agents",
        Autocomplete.AGENT_ID,
        ("AGENT_REGISTERED", "AGENT_UPDATED", "AGENT_DELETED"),
    ),
    "tasks": _Collection(
        "task_id",
        "get_all_agent_tasks",
        Autocomplete.AGENT_TASK_ID,
        ("AGENT_TASKED", "TASK_DELETED"),
    ),
    "listeners": _Collection(
        "listener_id",
        "get_all_listeners",
        Autocomplete.LISTENER_ID,
        ("LISTENER_CREATED", "LISTENER_ADDED", "LISTENER_UPDATED", "LISTENER_REMOVED"),
        Autocomplete.LISTENER_ID_WITH_PARAMETERS,
    ),
    "listener_templates": _Collection(
        "listener_template_id",
        "get_all_listener_templates",
        Autocomplete.LISTENER_TEMPLATE_ID,
    ),
    "agent_generators": _Collection(
        "agent_generator_id",
        "get_all_agent_generators",
        Autocomplete.AGENT_GENERATOR_ID,
        (
            "AGENT_GENERATOR_CREATED",
            "AGENT_GENERATOR_ADDED",
            "AGENT_GENERATOR_UPDATED",
            "AGENT_GENERATOR_REMOVED",
        ),
        Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS,
    ),
    "agent_templates": _Collection(
        "agent_template_id",
        "get_all_agent_templates",
        Autocomplete.AGENT_TEMPLATE_ID,
    ),
}


class CompletionDataProvider:
    def __init__(self, rest_api):
        self.rest_api = rest_api
        self._snapshots: dict[str, dict[str, dict[str, Any]]] = {}

    def rows(self, collection: str) -> list[dict[str, Any]]:
        return list(self._snapshots.get(collection, {}).values())

    def has_snapshot(self, collection: str) -> bool:
        return collection in self._snapshots

    def resolutions(self, collections: Iterable[str]) -> AutocompleteResolutions:
        resolutions = {}
        for name in collections:
            collection = _COLLECTIONS[name]
            rows = self._snapshots.get(name, {})
            resolutions[collection.resolution] = list(rows)
            if collection.parameter_resolution is not None:
                resolutions[collection.parameter_resolution] = {
                    identifier: dict.fromkeys(row["parameters"])
                    for identifier, row in rows.items()
                }
        return resolutions

    def create_view(
        self,
        collections: Iterable[str],
        on_change: Callable[[str], None],
        on_error: Callable[[str, Exception], None],
    ) -> CompletionDataView:
        return CompletionDataView(
            self, tuple(dict.fromkeys(collections)), on_change, on_error
        )


class CompletionDataView:
    def __init__(self, provider, collections, on_change, on_error):
        self._provider = provider
        self._collections = collections
        self._on_change = on_change
        self._on_error = on_error
        self._dirty: dict[str, None] = {}
        self._handlers: dict[str, EventHandler] = {}
        self._refresh_task: asyncio.Task | None = None
        self._started = False
        self._closed = False

        for name in collections:
            for event_type in _COLLECTIONS[name].events:
                self._handlers[event_type] = self._event_handler(name)

    def _event_handler(self, name: str) -> EventHandler:
        async def handle_event(_event):
            if not self._closed:
                self._dirty[name] = None
                self._start_refresh()

        return handle_event

    async def start(
        self,
        subscribe: Callable[[dict[str, EventHandler]], Awaitable[None]],
    ) -> None:
        await subscribe(self._handlers)
        self._started = True
        self._dirty.update(dict.fromkeys(self._collections))
        self._start_refresh()

    def _start_refresh(self) -> None:
        if self._started and self._refresh_task is None:
            self._refresh_task = asyncio.create_task(self._refresh())

    async def _refresh(self) -> None:
        try:
            while self._dirty and not self._closed:
                name = next(iter(self._dirty))
                del self._dirty[name]
                collection = _COLLECTIONS[name]
                try:
                    rows = await getattr(
                        self._provider.rest_api, collection.fetch_method
                    )()
                    snapshot = {}
                    for row in rows:
                        identifier = row[collection.identifier]
                        if not isinstance(identifier, str):
                            raise ValueError("Completion identifiers must be strings.")
                        if collection.parameter_resolution is not None:
                            if not isinstance(row["parameters"], dict):
                                raise ValueError(
                                    "Completion parameters must be an object."
                                )
                        snapshot[identifier] = row
                    if not self._closed:
                        self._provider._snapshots[name] = snapshot
                        self._on_change(name)
                except Exception as exc:
                    self._on_error(name, exc)
                # Events during a fetch request another snapshot, never replay an older delta.
        finally:
            self._refresh_task = None

    async def wait_idle(self) -> None:
        while self._refresh_task is not None:
            await asyncio.shield(self._refresh_task)

    async def close(self) -> None:
        self._closed = True
        self._dirty.clear()
        if self._refresh_task is not None:
            task = self._refresh_task
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
