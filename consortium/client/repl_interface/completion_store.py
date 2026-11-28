import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from consortium.client.client_rest_api import RestAPI
from consortium.client.client_websockets_events_api import (
    EventHandler,
    WebsocketsEventsAPI,
)
from consortium.client.repl_interface.autocompletes import Autocomplete

type _SourceFetcher = Callable[[RestAPI], Awaitable[list[dict[str, Any]]]]


@dataclass(frozen=True)
class _Source:
    label: str
    fetch: _SourceFetcher
    id_key: str
    sentinel: Autocomplete
    events: tuple[str, ...] = ()
    parameter_sentinel: Autocomplete | None = None

    @property
    def sentinels(self) -> tuple[Autocomplete, ...]:
        if self.parameter_sentinel is None:
            return (self.sentinel,)
        return (self.sentinel, self.parameter_sentinel)


_SOURCES: tuple[_Source, ...] = (
    _Source(
        "assets",
        lambda rest_api: rest_api.get_all_assets(),
        "resource_id",
        Autocomplete.ASSET_ID,
        ("ASSET_CREATED", "ASSET_DELETED"),
    ),
    _Source(
        "artifacts",
        lambda rest_api: rest_api.get_all_artifacts(),
        "resource_id",
        Autocomplete.ARTIFACT_ID,
        ("ARTIFACT_CREATED", "ARTIFACT_DELETED"),
    ),
    _Source(
        "payloads",
        lambda rest_api: rest_api.get_all_payloads(),
        "resource_id",
        Autocomplete.PAYLOAD_ID,
        ("PAYLOAD_CREATED", "PAYLOAD_DELETED"),
    ),
    _Source(
        "agents",
        lambda rest_api: rest_api.get_all_agents(),
        "agent_id",
        Autocomplete.AGENT_ID,
        ("AGENT_REGISTERED", "AGENT_DEREGISTERED", "AGENT_DELETED"),
    ),
    _Source(
        "tasks",
        lambda rest_api: rest_api.get_all_agent_tasks(),
        "task_id",
        Autocomplete.AGENT_TASK_ID,
        ("AGENT_TASKED", "TASK_DELETED"),
    ),
    _Source(
        "listeners",
        lambda rest_api: rest_api.get_all_listeners(),
        "listener_id",
        Autocomplete.LISTENER_ID,
        ("LISTENER_CREATED", "LISTENER_ADDED", "LISTENER_UPDATED", "LISTENER_REMOVED"),
        Autocomplete.LISTENER_ID_WITH_PARAMETERS,
    ),
    _Source(
        "listener templates",
        lambda rest_api: rest_api.get_all_listener_templates(),
        "listener_template_id",
        Autocomplete.LISTENER_TEMPLATE_ID,
    ),
    _Source(
        "agent generators",
        lambda rest_api: rest_api.get_all_agent_generators(),
        "agent_generator_id",
        Autocomplete.AGENT_GENERATOR_ID,
        (
            "AGENT_GENERATOR_CREATED",
            "AGENT_GENERATOR_ADDED",
            "AGENT_GENERATOR_UPDATED",
            "AGENT_GENERATOR_REMOVED",
        ),
        Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS,
    ),
    _Source(
        "agent templates",
        lambda rest_api: rest_api.get_all_agent_templates(),
        "agent_template_id",
        Autocomplete.AGENT_TEMPLATE_ID,
    ),
    _Source(
        "users",
        lambda rest_api: rest_api.get_all_users_info(),
        "user_id",
        Autocomplete.USER_ID,
        ("USER_LOGGED_IN", "USER_LOGGED_OUT"),
    ),
    _Source(
        "user accounts",
        lambda rest_api: rest_api.get_all_user_accounts(),
        "user_account_id",
        Autocomplete.USER_ACCOUNT_ID,
    ),
)

_SENTINEL_TO_SOURCE: dict[Autocomplete, _Source] = {
    sentinel: source for source in _SOURCES for sentinel in source.sentinels
}


def _extract_resolutions(source: _Source, rows: Any) -> dict[Autocomplete, Any]:
    identifiers: dict[str, None] = {}
    parameters: dict[str, dict[str, None]] = {}
    for row in rows:
        identifier = row[source.id_key]
        if not isinstance(identifier, str):
            raise ValueError("Completion identifiers must be strings.")
        identifiers[identifier] = None
        if source.parameter_sentinel is not None:
            row_parameters = row["parameters"]
            if not isinstance(row_parameters, dict):
                raise ValueError("Completion parameters must be an object.")
            parameters[identifier] = dict.fromkeys(row_parameters)

    resolutions: dict[Autocomplete, Any] = {source.sentinel: list(identifiers)}
    if source.parameter_sentinel is not None:
        resolutions[source.parameter_sentinel] = parameters
    return resolutions


class CompletionStore:
    def __init__(
        self,
        rest_api: RestAPI,
        websockets_api: WebsocketsEventsAPI,
        on_error: Callable[[str, Exception], None] | None = None,
    ):
        self._rest_api = rest_api
        self._websockets_api = websockets_api
        self._on_error = on_error
        self._resolutions: dict[Autocomplete, Any] = {
            sentinel: ({} if sentinel is source.parameter_sentinel else [])
            for source in _SOURCES
            for sentinel in source.sentinels
        }
        self._dirty: set[_Source] = set()
        self._in_flight: dict[_Source, asyncio.Task[bool]] = {}
        self._handlers: dict[str, EventHandler] = {}
        self._active = False

    @staticmethod
    def manages(sentinel: Autocomplete) -> bool:
        return sentinel in _SENTINEL_TO_SOURCE

    def invalidate(self, sentinel: Autocomplete) -> None:
        source = _SENTINEL_TO_SOURCE.get(sentinel)
        if self._active and source is not None:
            self._dirty.add(source)

    async def get(self, sentinel: Autocomplete) -> Any:
        source = _SENTINEL_TO_SOURCE[sentinel]
        while self._active and (source in self._dirty or source in self._in_flight):
            task = self._in_flight.get(source)
            if task is None:
                self._dirty.discard(source)
                task = asyncio.create_task(self._fetch(source))
                self._in_flight[source] = task
            # Shield so a cancelled keystroke completion does not abort a shared fetch.
            if not await asyncio.shield(task):
                break
        return self._resolutions[sentinel]

    async def _fetch(self, source: _Source) -> bool:
        try:
            rows = await source.fetch(self._rest_api)
            extracted = _extract_resolutions(source, rows)
            if self._active:
                self._resolutions.update(extracted)
            return True
        except Exception as exc:
            if self._active and self._on_error is not None:
                self._on_error(source.label, exc)
            return False
        finally:
            self._in_flight.pop(source, None)

    def _make_event_handler(self, event_type: str, source: _Source) -> EventHandler:
        async def handle_event(_event: dict[str, Any]) -> None:
            if self._active and self._handlers.get(event_type) is handle_event:
                self._dirty.add(source)

        return handle_event

    async def start(self) -> None:
        if self._active:
            return
        handlers = {
            event_type: self._make_event_handler(event_type, source)
            for source in _SOURCES
            for event_type in source.events
        }
        self._handlers = handlers
        try:
            await self._websockets_api.subscribe_to_events(handlers)
        except BaseException:
            self._handlers = {}
            raise

        self._active = True
        self._dirty = set(_SOURCES)

    async def stop(self) -> None:
        self._active = False
        self._dirty.clear()
        self._handlers = {}
        tasks = tuple(self._in_flight.values())
        self._in_flight.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
