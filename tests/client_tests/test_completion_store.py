import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.client.exceptions.rest_api_exceptions import RestAPIOperationError
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.completion_store import (
    CompletionCollection,
    CompletionStore,
    get_collections_for_autocompletes,
)

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _Events:
    connected = True

    def __init__(self):
        self.handlers = {}
        self.on_subscribe = None

    async def subscribe_to_events(self, event_handlers):
        for event_type, handler in event_handlers.items():
            self.handlers[event_type] = handler
            if self.on_subscribe is not None:
                await self.on_subscribe(event_type)

    async def unsubscribe_from_events(self, event_handlers):
        for event_type, handler in event_handlers.items():
            if self.handlers.get(event_type) is handler:
                del self.handlers[event_type]

    async def emit(self, event_type, data=None):
        if event_type in self.handlers:
            await self.handlers[event_type]({"type": event_type, "data": data})


@pytest.fixture
def completion():
    rest = SimpleNamespace(
        get_all_assets=AsyncMock(return_value=[]),
        get_all_artifacts=AsyncMock(return_value=[]),
        get_all_payloads=AsyncMock(return_value=[]),
        get_all_agents=AsyncMock(return_value=[]),
        get_all_agent_tasks=AsyncMock(return_value=[]),
        get_all_listeners=AsyncMock(return_value=[]),
        get_all_listener_templates=AsyncMock(return_value=[]),
        get_all_agent_generators=AsyncMock(return_value=[]),
        get_all_agent_templates=AsyncMock(return_value=[]),
    )
    events = _Events()
    store = CompletionStore(rest, events)
    return store, rest, events


async def test_initial_loading_does_not_wait_for_optional_rest(completion):
    store, rest, _ = completion
    fetching = asyncio.Event()
    release = asyncio.Event()

    async def fetch():
        fetching.set()
        await release.wait()
        return [{"resource_id": "asset"}]

    rest.get_all_assets.side_effect = fetch
    await store.start([CompletionCollection.ASSETS])
    await fetching.wait()
    assert (
        store.get_resolutions([CompletionCollection.ASSETS])[Autocomplete.ASSET_ID]
        == []
    )
    release.set()
    await store.wait_idle()
    assert store.get_resolutions([CompletionCollection.ASSETS])[
        Autocomplete.ASSET_ID
    ] == ["asset"]
    await store.stop()


async def test_subscription_ack_events_trigger_reconciliation(completion):
    store, rest, events = completion
    rest.get_all_assets.return_value = [{"resource_id": "asset"}]

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            await events.emit(event_type, {"resource_id": "asset"})

    events.on_subscribe = during_subscribe
    await store.start([CompletionCollection.ASSETS])
    await store.wait_idle()
    assert store.get_resolutions([CompletionCollection.ASSETS])[
        Autocomplete.ASSET_ID
    ] == ["asset"]
    await store.stop()


async def test_partial_subscription_create_delete_gap_does_not_resurrect_ids(
    completion,
):
    store, rest, events = completion

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            rest.get_all_assets.return_value = [{"resource_id": "temporary"}]
            await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
            rest.get_all_assets.return_value = []
            await events.emit("ASSET_DELETED", {"resource_id": "temporary"})

    events.on_subscribe = during_subscribe
    await store.start([CompletionCollection.ASSETS])
    await store.wait_idle()
    assert (
        store.get_resolutions([CompletionCollection.ASSETS])[Autocomplete.ASSET_ID]
        == []
    )
    # A queued earlier create callback also fetches current state instead of replaying data.
    await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
    await store.wait_idle()
    assert (
        store.get_resolutions([CompletionCollection.ASSETS])[Autocomplete.ASSET_ID]
        == []
    )
    await store.stop()


async def test_events_during_snapshot_fetch_force_another_snapshot(completion):
    store, rest, events = completion
    fetching = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        if calls == 1:
            fetching.set()
            await release.wait()
            return [{"agent_id": "deleted"}]
        return []

    rest.get_all_agents.side_effect = fetch
    await store.start([CompletionCollection.AGENTS])
    await fetching.wait()
    await events.emit("AGENT_DELETED", {"agent_id": "deleted"})
    release.set()
    await store.wait_idle()
    assert calls == 2
    assert (
        store.get_resolutions([CompletionCollection.AGENTS])[Autocomplete.AGENT_ID]
        == []
    )
    await store.stop()


async def test_event_bursts_coalesce_into_one_refresh(completion):
    store, rest, events = completion
    await store.start([CompletionCollection.ASSETS])
    await store.wait_idle()
    rest.get_all_assets.reset_mock()
    for index in range(20):
        await events.emit("ASSET_CREATED", {"resource_id": str(index)})
    await store.wait_idle()
    rest.get_all_assets.assert_awaited_once()
    await store.stop()


async def test_fetch_failures_retain_prior_snapshot_and_report_the_cause(completion):
    store, rest, _ = completion
    rest.get_all_agents.return_value = [{"agent_id": "existing"}]
    await store.start([CompletionCollection.AGENTS])
    await store.wait_idle()
    await store.stop()

    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    rest.get_all_agents.side_effect = error
    on_error = Mock()
    await store.start([CompletionCollection.AGENTS], on_error=on_error)
    await store.wait_idle()
    assert store.get_resolutions([CompletionCollection.AGENTS])[
        Autocomplete.AGENT_ID
    ] == ["existing"]
    on_error.assert_called_once_with(CompletionCollection.AGENTS, error)
    await store.stop()


async def test_failure_of_one_collection_does_not_skip_other_collections(completion):
    store, rest, _ = completion
    rest.get_all_assets.side_effect = RestAPIOperationError(
        403, "FORBIDDEN", "Denied", None
    )
    rest.get_all_artifacts.return_value = [{"resource_id": "artifact"}]
    errors = Mock()
    await store.start(
        [CompletionCollection.ASSETS, CompletionCollection.ARTIFACTS],
        on_error=errors,
    )
    await store.wait_idle()
    resolutions = store.get_resolutions(
        [CompletionCollection.ASSETS, CompletionCollection.ARTIFACTS]
    )
    assert resolutions[Autocomplete.ASSET_ID] == []
    assert resolutions[Autocomplete.ARTIFACT_ID] == ["artifact"]
    assert errors.call_args.args[0] == CompletionCollection.ASSETS
    await store.stop()


@pytest.mark.parametrize("invalid", [[{}], [{"agent_id": None}], [None], None])
async def test_malformed_completion_snapshots_are_reported_without_publication(
    completion, invalid
):
    store, rest, _ = completion
    rest.get_all_agents.return_value = invalid
    errors = Mock()
    await store.start([CompletionCollection.AGENTS], on_error=errors)
    await store.wait_idle()
    assert (
        store.get_resolutions([CompletionCollection.AGENTS])[Autocomplete.AGENT_ID]
        == []
    )
    errors.assert_called_once()
    await store.stop()


async def test_listener_parameters_and_template_ids_share_the_store(completion):
    store, rest, events = completion
    rest.get_all_listeners.return_value = [
        {"listener_id": "listener", "parameters": {"port": 80}}
    ]
    rest.get_all_listener_templates.return_value = [
        {"listener_template_id": "template"}
    ]
    await store.start(
        [CompletionCollection.LISTENERS, CompletionCollection.LISTENER_TEMPLATES]
    )
    await store.wait_idle()
    resolutions = store.get_resolutions(
        [CompletionCollection.LISTENERS, CompletionCollection.LISTENER_TEMPLATES]
    )
    assert resolutions[Autocomplete.LISTENER_ID] == ["listener"]
    assert resolutions[Autocomplete.LISTENER_ID_WITH_PARAMETERS] == {
        "listener": {"port": None}
    }
    assert resolutions[Autocomplete.LISTENER_TEMPLATE_ID] == ["template"]
    assert {
        "LISTENER_CREATED",
        "LISTENER_ADDED",
        "LISTENER_UPDATED",
        "LISTENER_REMOVED",
    } <= events.handlers.keys()
    await store.stop(unsubscribe=True)
    assert events.handlers == {}


async def test_agent_and_task_lifecycle_subscriptions_are_complete(completion):
    store, rest, events = completion
    await store.start([CompletionCollection.AGENTS, CompletionCollection.TASKS])
    await store.wait_idle()
    assert {
        "AGENT_REGISTERED",
        "AGENT_UPDATED",
        "AGENT_DEREGISTERED",
        "AGENT_DELETED",
        "AGENT_TASKED",
        "TASK_DELETED",
    } <= events.handlers.keys()
    rest.get_all_agents.return_value = [{"agent_id": "new"}]
    await events.emit("AGENT_REGISTERED")
    await store.wait_idle()
    assert store.get_resolutions([CompletionCollection.AGENTS])[
        Autocomplete.AGENT_ID
    ] == ["new"]
    rest.get_all_agents.return_value = []
    await events.emit("AGENT_DEREGISTERED")
    await store.wait_idle()
    assert (
        store.get_resolutions([CompletionCollection.AGENTS])[Autocomplete.AGENT_ID]
        == []
    )
    rest.get_all_agents.return_value = [{"agent_id": "returned"}]
    await events.emit("AGENT_REGISTERED")
    await store.wait_idle()
    assert store.get_resolutions([CompletionCollection.AGENTS])[
        Autocomplete.AGENT_ID
    ] == ["returned"]
    rest.get_all_agents.return_value = []
    await events.emit("AGENT_DELETED")
    await store.wait_idle()
    assert (
        store.get_resolutions([CompletionCollection.AGENTS])[Autocomplete.AGENT_ID]
        == []
    )
    await store.stop()


async def test_stopping_cancels_refresh_unsubscribes_and_ignores_stale_handlers(
    completion,
):
    store, rest, events = completion
    fetching = asyncio.Event()
    cancelled = asyncio.Event()

    async def fetch():
        fetching.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    rest.get_all_agents.side_effect = fetch
    change_listener = Mock()
    on_error = Mock()
    store.add_change_listener(change_listener)
    await store.start([CompletionCollection.AGENTS], on_error=on_error)
    stale_handler = events.handlers["AGENT_REGISTERED"]
    await fetching.wait()
    await store.stop(unsubscribe=True)

    assert not store.is_active
    assert cancelled.is_set()
    assert events.handlers == {}
    await stale_handler({"type": "AGENT_REGISTERED"})
    await store.wait_idle()
    rest.get_all_agents.assert_awaited_once()
    change_listener.assert_not_called()
    on_error.assert_not_called()


async def test_restarting_with_new_collections_ignores_stale_generation_handlers(
    completion,
):
    store, rest, events = completion
    await store.start([CompletionCollection.AGENTS])
    stale_handler = events.handlers["AGENT_REGISTERED"]
    await store.wait_idle()
    rest.get_all_agents.reset_mock()

    await store.start([CompletionCollection.ASSETS])
    await store.wait_idle()
    assert "AGENT_REGISTERED" not in events.handlers
    assert "ASSET_CREATED" in events.handlers

    await stale_handler({"type": "AGENT_REGISTERED"})
    await store.wait_idle()
    rest.get_all_agents.assert_not_awaited()
    await store.stop()


def test_get_collections_for_autocompletes_maps_store_sentinels_and_ignores_local_ones():
    collections = get_collections_for_autocompletes(
        [
            Autocomplete.COMMANDS,
            Autocomplete.CLIENT_SESSION_ID,
            Autocomplete.TEMPLATE_OPTION,
            Autocomplete.LISTENER_ID,
            Autocomplete.LISTENER_ID_WITH_PARAMETERS,
            Autocomplete.AGENT_GENERATOR_ID_WITH_PARAMETERS,
            Autocomplete.ASSET_ID,
        ]
    )

    assert collections == (
        CompletionCollection.LISTENERS,
        CompletionCollection.AGENT_GENERATORS,
        CompletionCollection.ASSETS,
    )


async def test_start_defaults_to_all_collections(completion):
    store, rest, events = completion
    await store.start()
    await store.wait_idle()

    rest.get_all_assets.assert_awaited_once()
    rest.get_all_artifacts.assert_awaited_once()
    rest.get_all_payloads.assert_awaited_once()
    rest.get_all_agents.assert_awaited_once()
    rest.get_all_agent_tasks.assert_awaited_once()
    rest.get_all_listeners.assert_awaited_once()
    rest.get_all_listener_templates.assert_awaited_once()
    rest.get_all_agent_generators.assert_awaited_once()
    rest.get_all_agent_templates.assert_awaited_once()
    assert {
        "ASSET_CREATED",
        "AGENT_REGISTERED",
        "LISTENER_CREATED",
    } <= events.handlers.keys()
    await store.stop()


async def test_change_listeners_receive_updates_until_removed(completion):
    store, rest, events = completion
    listener = Mock()
    assert not store.has_change_listeners
    store.add_change_listener(listener)
    store.add_change_listener(listener)
    assert store.has_change_listeners

    await store.start([CompletionCollection.ASSETS])
    await store.wait_idle()
    listener.assert_called_once_with(CompletionCollection.ASSETS)

    listener.reset_mock()
    store.remove_change_listener(listener)
    store.remove_change_listener(listener)
    assert not store.has_change_listeners
    rest.get_all_assets.return_value = [{"resource_id": "asset-2"}]
    await events.emit("ASSET_CREATED")
    await store.wait_idle()
    listener.assert_not_called()
    await store.stop()


async def test_stop_without_unsubscribe_cancels_refresh_without_unsubscribing(
    completion,
):
    store, rest, events = completion
    fetching = asyncio.Event()
    cancelled = asyncio.Event()

    async def fetch():
        fetching.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    rest.get_all_agents.side_effect = fetch
    await store.start([CompletionCollection.AGENTS])
    await fetching.wait()

    await store.stop()

    assert not store.is_active
    assert cancelled.is_set()
    assert "AGENT_REGISTERED" in events.handlers


async def test_dirty_collections_refresh_concurrently(completion):
    store, rest, _ = completion
    assets_started = asyncio.Event()
    artifacts_started = asyncio.Event()

    async def fetch_assets():
        assets_started.set()
        await artifacts_started.wait()
        return [{"resource_id": "asset"}]

    async def fetch_artifacts():
        artifacts_started.set()
        await assets_started.wait()
        return [{"resource_id": "artifact"}]

    rest.get_all_assets.side_effect = fetch_assets
    rest.get_all_artifacts.side_effect = fetch_artifacts
    await store.start([CompletionCollection.ASSETS, CompletionCollection.ARTIFACTS])
    await asyncio.wait_for(store.wait_idle(), timeout=1.0)

    resolutions = store.get_resolutions(
        [CompletionCollection.ASSETS, CompletionCollection.ARTIFACTS]
    )
    assert resolutions[Autocomplete.ASSET_ID] == ["asset"]
    assert resolutions[Autocomplete.ARTIFACT_ID] == ["artifact"]
    await store.stop()


async def test_stop_cancels_all_concurrent_in_flight_fetches(completion):
    store, rest, _ = completion
    started = set()
    both_started = asyncio.Event()
    cancelled = set()

    def make_fetch(name):
        async def fetch():
            started.add(name)
            if len(started) == 2:
                both_started.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.add(name)

        return fetch

    rest.get_all_assets.side_effect = make_fetch("assets")
    rest.get_all_artifacts.side_effect = make_fetch("artifacts")
    await store.start([CompletionCollection.ASSETS, CompletionCollection.ARTIFACTS])
    await asyncio.wait_for(both_started.wait(), timeout=1.0)

    await store.stop()

    assert not store.is_active
    assert cancelled == {"assets", "artifacts"}
