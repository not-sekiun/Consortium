import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from consortium.client.client_rest_api import RestAPI
from consortium.client.client_websockets_events_api import (
    EventHandler,
    WebsocketsEventsAPI,
)
from consortium.client.repl_interface.autocompletes import (
    Autocomplete,
    AutocompleteResolutions,
)


class CompletionCollection(StrEnum):
    ASSETS = "assets"
    ARTIFACTS = "artifacts"
    PAYLOADS = "payloads"
    AGENTS = "agents"
    TASKS = "tasks"
    LISTENERS = "listeners"
    LISTENER_TEMPLATES = "listener_templates"
    AGENT_GENERATORS = "agent_generators"
    AGENT_TEMPLATES = "agent_templates"


@dataclass(frozen=True)
class _CollectionSpec:
    identifier: str
    fetch: Callable[[RestAPI], Awaitable[list[dict[str, Any]]]]
    resolution: Autocomplete
    events: tuple[str, ...] = ()
    parameter_resolution: Autocomplete | None = None

    def index_rows(self, rows: Any) -> dict[str, dict[str, Any]]:
        snapshot: dict[str, dict[str, Any]] = {}
        for row in rows:
            identifier = row[self.identifier]
            if not isinstance(identifier, str):
                raise ValueError("Completion identifiers must be strings.")
            if self.parameter_resolution is not None and not isinstance(
                row["parameters"], dict
            ):
                raise ValueError("Completion parameters must be an object.")
            snapshot[identifier] = row
        return snapshot

    def build_resolutions(
        self, snapshot: dict[str, dict[str, Any]]
    ) -> AutocompleteResolutions:
        resolutions: dict[Autocomplete, Any] = {self.resolution: list(snapshot)}
        if self.parameter_resolution is not None:
            resolutions[self.parameter_resolution] = {
                identifier: dict.fromkeys(row["parameters"])
                for identifier, row in snapshot.items()
            }
        return resolutions


_COLLECTIONS: dict[CompletionCollection, _CollectionSpec] = {
    CompletionCollection.ASSETS: _CollectionSpec(
        "resource_id",
        lambda api: api.get_all_assets(),
        Autocomplete.ASSET_ID,
        ("ASSET_CREATED", "ASSET_UPDATED", "ASSET_DELETED"),
    ),
    CompletionCollection.ARTIFACTS: _CollectionSpec(
        "resource_id",
        lambda api: api.get_all_artifacts(),
        Autocomplete.ARTIFACT_ID,
        ("ARTIFACT_CREATED", "ARTIFACT_UPDATED", "ARTIFACT_DELETED"),
    ),
    CompletionCollection.PAYLOADS: _CollectionSpec(
        "resource_id",
        lambda api: api.get_all_payloads(),
        Autocomplete.PAYLOAD_ID,
        ("PAYLOAD_CREATED", "PAYLOAD_UPDATED", "PAYLOAD_DELETED"),
    ),
    CompletionCollection.AGENTS: _CollectionSpec(
        "agent_id",
        lambda api: api.get_all_agents(),
        Autocomplete.AGENT_ID,
        ("AGENT_REGISTERED", "AGENT_UPDATED", "AGENT_DELETED"),
    ),
    CompletionCollection.TASKS: _CollectionSpec(
        "task_id",
        lambda api: api.get_all_agent_tasks(),
        Autocomplete.AGENT_TASK_ID,
        ("AGENT_TASKED", "TASK_DELETED"),
    ),
    CompletionCollection.LISTENERS: _CollectionSpec(
        "listener_id",
        lambda api: api.get_all_listeners(),
        Autocomplete.LISTENER_ID,
        ("LISTENER_CREATED", "LISTENER_ADDED", "LISTENER_UPDATED", "LISTENER_REMOVED"),
        Autocomplete.LISTENER_ID_WITH_PARAMETERS,
    ),
    CompletionCollection.LISTENER_TEMPLATES: _CollectionSpec(
        "listener_template_id",
        lambda api: api.get_all_listener_templates(),
        Autocomplete.LISTENER_TEMPLATE_ID,
    ),
    CompletionCollection.AGENT_GENERATORS: _CollectionSpec(
        "agent_generator_id",
        lambda api: api.get_all_agent_generators(),
        Autocomplete.AGENT_GENERATOR_ID,
        (
            "AGENT_GENERATOR_CREATED",
            "AGENT_GENERATOR_ADDED",
            "AGENT_GENERATOR_UPDATED",
            "AGENT_GENERATOR_REMOVED",
        ),
        Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS,
    ),
    CompletionCollection.AGENT_TEMPLATES: _CollectionSpec(
        "agent_template_id",
        lambda api: api.get_all_agent_templates(),
        Autocomplete.AGENT_TEMPLATE_ID,
    ),
}


class CompletionStore:
    def __init__(self, rest_api: RestAPI, websockets_api: WebsocketsEventsAPI):
        self._rest_api = rest_api
        self._websockets_api = websockets_api
        self._snapshots: dict[CompletionCollection, dict[str, dict[str, Any]]] = {}
        self._dirty: dict[CompletionCollection, None] = {}
        self._handlers: dict[str, EventHandler] = {}
        self._refresh_task: asyncio.Task[None] | None = None
        self._on_change: Callable[[CompletionCollection], None] | None = None
        self._on_error: Callable[[CompletionCollection, Exception], None] | None = None
        self._active = False
        self._generation = 0

    @property
    def is_active(self) -> bool:
        return self._active

    def get_rows(self, collection: CompletionCollection) -> list[dict[str, Any]]:
        return list(self._snapshots.get(collection, {}).values())

    def has_snapshot(self, collection: CompletionCollection) -> bool:
        return collection in self._snapshots

    def get_resolutions(
        self, collections: Iterable[CompletionCollection]
    ) -> AutocompleteResolutions:
        resolutions: dict[Autocomplete, Any] = {}
        for collection in collections:
            spec = _COLLECTIONS[collection]
            resolutions.update(
                spec.build_resolutions(self._snapshots.get(collection, {}))
            )
        return resolutions

    def _make_event_handler(
        self, collection: CompletionCollection, generation: int
    ) -> EventHandler:
        async def handle_event(_event: dict[str, Any]) -> None:
            if self._active and self._generation == generation:
                self._dirty[collection] = None
                self._schedule_refresh()

        return handle_event

    async def start(
        self,
        collections: Iterable[CompletionCollection],
        on_change: Callable[[CompletionCollection], None] | None = None,
        on_error: Callable[[CompletionCollection, Exception], None] | None = None,
    ) -> None:
        if self._active or self._handlers or self._refresh_task is not None:
            await self.stop()

        keys = tuple(dict.fromkeys(collections))
        self._generation += 1
        generation = self._generation
        self._on_change = on_change
        self._on_error = on_error
        self._handlers = {
            event_type: self._make_event_handler(key, generation)
            for key in keys
            for event_type in _COLLECTIONS[key].events
        }
        try:
            if self._handlers:
                await self._websockets_api.subscribe_to_events(self._handlers)
        except BaseException:
            self._handlers = {}
            self._on_change = None
            self._on_error = None
            raise

        self._active = True
        self._dirty.update(dict.fromkeys(keys))
        self._schedule_refresh()

    def _schedule_refresh(self) -> None:
        if self._active and self._refresh_task is None:
            self._refresh_task = asyncio.create_task(self._refresh(self._generation))

    async def _refresh(self, generation: int) -> None:
        try:
            while self._dirty and self._active and self._generation == generation:
                key = next(iter(self._dirty))
                del self._dirty[key]
                spec = _COLLECTIONS[key]
                try:
                    rows = await spec.fetch(self._rest_api)
                    snapshot = spec.index_rows(rows)
                except Exception as exc:
                    if (
                        self._active
                        and self._generation == generation
                        and self._on_error is not None
                    ):
                        self._on_error(key, exc)
                    continue

                if self._active and self._generation == generation:
                    self._snapshots[key] = snapshot
                    if self._on_change is not None:
                        self._on_change(key)
                # Events during a fetch re-mark the collection dirty for another pass.
        finally:
            if self._generation == generation:
                self._refresh_task = None

    async def wait_idle(self) -> None:
        while self._refresh_task is not None:
            await asyncio.shield(self._refresh_task)

    async def stop(self) -> None:
        self._active = False
        self._generation += 1
        self._dirty.clear()
        self._on_change = None
        self._on_error = None

        task = self._refresh_task
        self._refresh_task = None
        handlers = self._handlers
        self._handlers = {}

        error: Exception | None = None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        if handlers and self._websockets_api.connected:
            try:
                await self._websockets_api.unsubscribe_from_events(handlers)
            except Exception as exc:
                error = exc

        if error is not None:
            raise error
