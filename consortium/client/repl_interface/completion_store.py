import asyncio
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from typing import Any

from consortium.api.events import EventHandler, WebsocketsEventsAPI
from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.event_models import EventMessageModel
from consortium.api.rest import RestAPI
from consortium.client.repl_interface.autocompletes import Autocomplete

# Fetches a source's completion identifiers, each with its parameter names (empty for
# sources without a parameter sentinel), in server order.
type _SourceFetcher = Callable[[RestAPI], Awaitable[dict[str, Iterable[str]]]]


def _fetch_rows[M](
    fetch_all: Callable[[RestAPI], Awaitable[list[M]]],
    identify: Callable[[M], object],
    parameters: Callable[[M], Iterable[str]] = lambda _model: (),
) -> _SourceFetcher:
    async def fetch(rest_api: RestAPI) -> dict[str, Iterable[str]]:
        rows: dict[str, Iterable[str]] = {}
        for model in await fetch_all(rest_api):
            rows.setdefault(str(identify(model)), parameters(model))
        return rows

    return fetch


@dataclass(frozen=True)
class _Source:
    label: str
    fetch: _SourceFetcher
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
        _fetch_rows(
            lambda rest_api: rest_api.get_all_assets(), lambda asset: asset.resource_id
        ),
        Autocomplete.ASSET_ID,
        ("ASSET_CREATED", "ASSET_DELETED"),
    ),
    _Source(
        "artifacts",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_artifacts(),
            lambda artifact: artifact.resource_id,
        ),
        Autocomplete.ARTIFACT_ID,
        ("ARTIFACT_CREATED", "ARTIFACT_DELETED"),
    ),
    _Source(
        "payloads",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_payloads(),
            lambda payload: payload.resource_id,
        ),
        Autocomplete.PAYLOAD_ID,
        ("PAYLOAD_CREATED", "PAYLOAD_DELETED"),
    ),
    _Source(
        "stages",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_stages(),
            lambda stage: stage.stage_id,
        ),
        Autocomplete.STAGE_ID,
        ("STAGE_CREATED", "STAGE_DELETED"),
    ),
    _Source(
        "agents",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_agents(), lambda agent: agent.agent_id
        ),
        Autocomplete.AGENT_ID,
        ("AGENT_REGISTERED", "AGENT_DEREGISTERED", "AGENT_DELETED"),
    ),
    _Source(
        "tasks",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_tasks(), lambda task: task.task_id
        ),
        Autocomplete.AGENT_TASK_ID,
        ("AGENT_TASKED", "TASK_DELETED"),
    ),
    _Source(
        "channels",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_channels(),
            lambda channel: channel.channel_id,
        ),
        Autocomplete.CHANNEL_ID,
        ("CHANNEL_OPENED", "CHANNEL_DISPOSED"),
    ),
    _Source(
        "listeners",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_listeners(),
            lambda listener: listener.listener_id,
            lambda listener: listener.parameters,
        ),
        Autocomplete.LISTENER_ID,
        ("LISTENER_CREATED", "LISTENER_UPDATED", "LISTENER_DELETED"),
        Autocomplete.LISTENER_ID_WITH_PARAMETERS,
    ),
    _Source(
        "listener templates",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_listener_templates(),
            lambda template: template.listener_template_id,
        ),
        Autocomplete.LISTENER_TEMPLATE_ID,
    ),
    _Source(
        "agent generators",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_agent_generators(),
            lambda generator: generator.agent_generator_id,
            lambda generator: generator.parameters,
        ),
        Autocomplete.AGENT_GENERATOR_ID,
        (
            "AGENT_GENERATOR_CREATED",
            "AGENT_GENERATOR_UPDATED",
            "AGENT_GENERATOR_DELETED",
        ),
        Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS,
    ),
    _Source(
        "agent templates",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_agent_templates(),
            lambda template: template.agent_template_id,
        ),
        Autocomplete.AGENT_TEMPLATE_ID,
    ),
    _Source(
        "remote providers",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_remote_providers(),
            lambda remote_provider: remote_provider.provider_id,
        ),
        Autocomplete.REMOTE_PROVIDER_ID,
    ),
    _Source(
        "users",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_users(), lambda user: user.user_id
        ),
        Autocomplete.USER_ID,
        ("USER_LOGGED_IN", "USER_LOGGED_OUT"),
    ),
    _Source(
        "user accounts",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_user_accounts(),
            lambda user_account: user_account.user_account_id,
        ),
        Autocomplete.USER_ACCOUNT_ID,
    ),
    _Source(
        "roles",
        _fetch_rows(
            lambda rest_api: rest_api.get_all_roles(), lambda role: role.role_id
        ),
        Autocomplete.ROLE_ID,
    ),
)

_SENTINEL_TO_SOURCE: dict[Autocomplete, _Source] = {
    sentinel: source for source in _SOURCES for sentinel in source.sentinels
}


def _resolutions(
    source: _Source, rows: dict[str, Iterable[str]]
) -> dict[Autocomplete, Any]:
    resolutions: dict[Autocomplete, Any] = {source.sentinel: list(rows)}
    if source.parameter_sentinel is not None:
        resolutions[source.parameter_sentinel] = {
            identifier: dict.fromkeys(parameters)
            for identifier, parameters in rows.items()
        }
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
        # Sources whose changes no event reports, or none that the user's role can read.
        self._unwatched: set[_Source] = set()
        # Sources whose last fetch failed.
        self._failed: set[_Source] = set()
        self._in_flight: dict[_Source, asyncio.Task[bool]] = {}
        self._handlers: dict[str, EventHandler] = {}
        # Those of `_handlers` whose events the user's role can read.
        self._permitted: dict[str, EventHandler] = {}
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
            fetched = await asyncio.shield(task)
            # No event reports its changes, so the next completion fetches it again.
            if source in self._unwatched:
                self._dirty.add(source)
                break
            if not fetched:
                break
        return self._resolutions[sentinel]

    async def _fetch(self, source: _Source) -> bool:
        try:
            rows = await source.fetch(self._rest_api)
            if self._active:
                self._resolutions.update(_resolutions(source, rows))
            self._failed.discard(source)
            return True
        except Exception as exc:
            # What the role may no longer list is not offered either.
            if isinstance(exc, RestAPIOperationError) and exc.status_code == 403:
                self._resolutions.update(_resolutions(source, {}))
            # Completions can fetch on every key typed, so a failure that lasts is
            # reported once.
            if (
                self._active
                and self._on_error is not None
                and source not in self._failed
            ):
                self._on_error(source.label, exc)
            self._failed.add(source)
            return False
        finally:
            self._in_flight.pop(source, None)

    def _make_event_handler(self, event_type: str, source: _Source) -> EventHandler:
        async def handle_event(_event: EventMessageModel) -> None:
            if self._active and self._handlers.get(event_type) is handle_event:
                self._dirty.add(source)

        return handle_event

    # The role may have gained or lost permissions, which decide what it can list and
    # which events it receives.
    async def _handle_user_updated(self, _event: EventMessageModel) -> None:
        if not self._active:
            return
        permitted = await self._websockets_api.update_permitted_subscriptions(
            event_handlers=self._handlers, subscribed=self._permitted
        )
        if self._active:
            self._watch(permitted)

    # Fetches everything again on the next completion, and what no permitted event
    # reports on every one.
    def _watch(self, permitted: dict[str, EventHandler]) -> None:
        self._permitted = permitted
        self._dirty = set(_SOURCES)
        self._unwatched = {
            source
            for source in _SOURCES
            if not source.events or not permitted.keys() >= set(source.events)
        }

    def stop_watching(self) -> None:
        self._watch({})

    async def start(self) -> None:
        if self._active:
            return
        handlers = {
            event_type: self._make_event_handler(event_type, source)
            for source in _SOURCES
            for event_type in source.events
        }
        handlers["USER_UPDATED"] = self._handle_user_updated
        self._handlers = handlers
        try:
            permitted = (
                await self._websockets_api.subscribe_to_permitted_events(handlers)
                if self._websockets_api.connected
                else {}
            )
        except BaseException:
            self._handlers = {}
            raise

        self._active = True
        self._watch(permitted)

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
