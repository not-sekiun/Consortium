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

    def empty_resolutions(self) -> AutocompleteResolutions:
        resolutions: dict[Autocomplete, Any] = {self.resolution: []}
        if self.parameter_resolution is not None:
            resolutions[self.parameter_resolution] = {}
        return resolutions

    def build_resolutions(self, rows: Any) -> AutocompleteResolutions:
        identifiers: dict[str, None] = {}
        parameters: dict[str, dict[str, None]] = {}
        for row in rows:
            identifier = row[self.identifier]
            if not isinstance(identifier, str):
                raise ValueError("Completion identifiers must be strings.")
            identifiers[identifier] = None
            if self.parameter_resolution is not None:
                row_parameters = row["parameters"]
                if not isinstance(row_parameters, dict):
                    raise ValueError("Completion parameters must be an object.")
                parameters[identifier] = dict.fromkeys(row_parameters)
        resolutions: dict[Autocomplete, Any] = {self.resolution: list(identifiers)}
        if self.parameter_resolution is not None:
            resolutions[self.parameter_resolution] = parameters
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

_AUTOCOMPLETE_TO_COLLECTION: dict[Autocomplete, CompletionCollection] = {
    sentinel: collection
    for collection, spec in _COLLECTIONS.items()
    for sentinel in (
        (spec.resolution, spec.parameter_resolution)
        if spec.parameter_resolution is not None
        else (spec.resolution,)
    )
}


def get_collections_for_autocompletes(
    autocompletes: Iterable[Autocomplete],
) -> tuple[CompletionCollection, ...]:
    return tuple(
        dict.fromkeys(
            _AUTOCOMPLETE_TO_COLLECTION[sentinel]
            for sentinel in autocompletes
            if sentinel in _AUTOCOMPLETE_TO_COLLECTION
        )
    )


class CompletionStore:
    def __init__(self, rest_api: RestAPI, websockets_api: WebsocketsEventsAPI):
        self._rest_api = rest_api
        self._websockets_api = websockets_api
        self._snapshots: dict[CompletionCollection, AutocompleteResolutions] = {}
        self._dirty: dict[CompletionCollection, None] = {}
        self._handlers: dict[str, EventHandler] = {}
        self._refresh_task: asyncio.Task[None] | None = None
        self._on_change: Callable[[CompletionCollection], None] | None = None
        self._on_error: Callable[[CompletionCollection, Exception], None] | None = None
        self._change_listeners: list[Callable[[CompletionCollection], None]] = []
        self._active = False
        self._generation = 0

    @property
    def is_active(self) -> bool:
        return self._active

    def add_change_listener(
        self, listener: Callable[[CompletionCollection], None]
    ) -> None:
        if listener not in self._change_listeners:
            self._change_listeners.append(listener)

    def remove_change_listener(
        self, listener: Callable[[CompletionCollection], None]
    ) -> None:
        try:
            self._change_listeners.remove(listener)
        except ValueError:
            pass

    def get_resolutions(
        self, collections: Iterable[CompletionCollection]
    ) -> AutocompleteResolutions:
        resolutions: dict[Autocomplete, Any] = {}
        for collection in collections:
            snapshot = self._snapshots.get(collection)
            if snapshot is None:
                resolutions.update(_COLLECTIONS[collection].empty_resolutions())
            else:
                resolutions.update(snapshot)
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
        collections: Iterable[CompletionCollection] = tuple(CompletionCollection),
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
                    snapshot = spec.build_resolutions(rows)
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
                    for listener in tuple(self._change_listeners):
                        listener(key)
                # Events during a fetch re-mark the collection dirty for another pass.
        finally:
            if self._generation == generation:
                self._refresh_task = None

    async def wait_idle(self) -> None:
        while self._refresh_task is not None:
            await asyncio.shield(self._refresh_task)

    async def stop(self, *, unsubscribe: bool = True) -> None:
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

        if unsubscribe and handlers and self._websockets_api.connected:
            try:
                await self._websockets_api.unsubscribe_from_events(handlers)
            except Exception as exc:
                error = exc

        if error is not None:
            raise error
