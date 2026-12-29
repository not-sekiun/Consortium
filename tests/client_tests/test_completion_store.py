import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.api.exceptions import RestAPIOperationError
from consortium.api.models.event_models import EventMessageModel
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.completion_store import CompletionStore
from tests.client_tests.conftest import make_rest_stub

# A fetched model: the completion store reads only its id and parameters.
_row = SimpleNamespace

pytestmark = pytest.mark.anyio


# An event frame as the events API hands it to a handler.
def _event(event_type: str, data: dict | None = None) -> EventMessageModel:
    return EventMessageModel(
        type="event", event_type=event_type, message="", data=data or {}
    )


class _Events:
    connected = True

    def __init__(self):
        self.handlers = {}
        self.on_subscribe = None
        self.forbidden = set()

    async def subscribe_to_permitted_events(self, event_handlers):
        permitted = {
            event_type: handler
            for event_type, handler in event_handlers.items()
            if event_type not in self.forbidden
        }
        for event_type, handler in permitted.items():
            self.handlers[event_type] = handler
            if self.on_subscribe is not None:
                await self.on_subscribe(event_type)
        return permitted

    async def update_permitted_subscriptions(self, event_handlers, subscribed):
        self.handlers.clear()
        return await self.subscribe_to_permitted_events(event_handlers)

    async def unsubscribe_from_events(self, event_handlers):
        for event_type, handler in event_handlers.items():
            if self.handlers.get(event_type) is handler:
                del self.handlers[event_type]

    async def emit(self, event_type, data=None):
        if event_type in self.handlers:
            await self.handlers[event_type](_event(event_type, data))


@pytest.fixture
def completion():
    rest = make_rest_stub()
    events = _Events()
    errors = Mock()
    store = CompletionStore(rest, events, on_error=errors)
    return store, rest, events, errors


async def test_start_and_events_do_not_fetch_until_get_is_requested(completion):
    store, rest, events, _ = completion
    rest.get_all_assets.return_value = [_row(resource_id="asset-1")]
    await store.start()
    await events.emit("AGENT_TASKED", {"task_id": "task-1"})

    for method in (
        "get_all_assets",
        "get_all_artifacts",
        "get_all_payloads",
        "get_all_stages",
        "get_all_agents",
        "get_all_tasks",
        "get_all_channels",
        "get_all_listeners",
        "get_all_listener_templates",
        "get_all_agent_generators",
        "get_all_agent_templates",
    ):
        getattr(rest, method).assert_not_awaited()

    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]
    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]
    rest.get_all_assets.assert_awaited_once()
    rest.get_all_tasks.assert_not_awaited()
    await store.stop()


async def test_subscription_ack_events_reconcile_on_demand(completion):
    store, rest, events, _ = completion
    rest.get_all_assets.return_value = [_row(resource_id="asset")]

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            await events.emit(event_type, {"resource_id": "asset"})

    events.on_subscribe = during_subscribe
    await store.start()
    assert await store.get(Autocomplete.ASSET_ID) == ["asset"]
    await store.stop()


async def test_partial_subscription_create_delete_gap_does_not_resurrect_ids(
    completion,
):
    store, rest, events, _ = completion

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            rest.get_all_assets.return_value = [_row(resource_id="temporary")]
            await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
            rest.get_all_assets.return_value = []
            await events.emit("ASSET_DELETED", {"resource_id": "temporary"})

    events.on_subscribe = during_subscribe
    await store.start()
    assert await store.get(Autocomplete.ASSET_ID) == []
    await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
    assert await store.get(Autocomplete.ASSET_ID) == []
    await store.stop()


async def test_events_during_in_flight_fetch_force_another_fetch(completion):
    store, rest, events, _ = completion
    fetching = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        if calls == 1:
            fetching.set()
            await release.wait()
            return [_row(agent_id="deleted")]
        return []

    rest.get_all_agents.side_effect = fetch
    await store.start()
    get_task = asyncio.create_task(store.get(Autocomplete.AGENT_ID))
    await fetching.wait()
    await events.emit("AGENT_DELETED", {"agent_id": "deleted"})
    release.set()

    assert await get_task == []
    assert calls == 2
    await store.stop()


async def test_concurrent_callers_and_cancelled_caller_share_one_in_flight_fetch(
    completion,
):
    store, rest, _, _ = completion
    fetching = asyncio.Event()
    release = asyncio.Event()

    async def fetch():
        fetching.set()
        await release.wait()
        return [_row(resource_id="asset-1")]

    rest.get_all_assets.side_effect = fetch
    await store.start()

    first = asyncio.create_task(store.get(Autocomplete.ASSET_ID))
    await fetching.wait()
    second = asyncio.create_task(store.get(Autocomplete.ASSET_ID))
    await asyncio.sleep(0)

    # Cancelling an outdated keystroke completion does not abort the shared fetch.
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first

    release.set()
    assert await second == ["asset-1"]
    rest.get_all_assets.assert_awaited_once()
    await store.stop()


async def test_event_bursts_coalesce_into_one_fetch_on_next_get(completion):
    store, rest, events, _ = completion
    await store.start()
    assert await store.get(Autocomplete.ASSET_ID) == []
    rest.get_all_assets.reset_mock()

    for index in range(20):
        await events.emit("ASSET_CREATED", {"resource_id": str(index)})
    rest.get_all_assets.assert_not_awaited()

    rest.get_all_assets.return_value = [_row(resource_id="latest")]
    assert await store.get(Autocomplete.ASSET_ID) == ["latest"]
    rest.get_all_assets.assert_awaited_once()
    await store.stop()


async def test_fetch_failures_retain_prior_snapshot_and_do_not_loop(completion):
    store, rest, events, errors = completion
    rest.get_all_agents.return_value = [_row(agent_id="existing")]
    await store.start()
    assert await store.get(Autocomplete.AGENT_ID) == ["existing"]

    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    rest.get_all_agents.side_effect = error
    await events.emit("AGENT_REGISTERED", {"agent_id": "other"})

    assert await store.get(Autocomplete.AGENT_ID) == ["existing"]
    errors.assert_called_once_with("agents", error)
    # Subsequent gets while clean do not re-hit the failing endpoint until another event.
    assert await store.get(Autocomplete.AGENT_ID) == ["existing"]
    assert errors.call_count == 1
    await store.stop()


async def test_failure_of_one_source_does_not_affect_other_sources(completion):
    store, rest, _, errors = completion
    rest.get_all_assets.side_effect = RestAPIOperationError(
        403, "FORBIDDEN", "Denied", None
    )
    rest.get_all_artifacts.return_value = [_row(resource_id="artifact")]
    await store.start()

    assert await store.get(Autocomplete.ASSET_ID) == []
    assert await store.get(Autocomplete.ARTIFACT_ID) == ["artifact"]
    assert errors.call_args.args[0] == "assets"
    await store.stop()


async def test_listener_id_and_parameter_sentinels_share_one_fetch(completion):
    store, rest, _, _ = completion
    rest.get_all_listeners.return_value = [
        _row(listener_id="listener", parameters={"port": 80})
    ]
    rest.get_all_listener_templates.return_value = [
        _row(listener_template_id="template")
    ]
    await store.start()

    assert await store.get(Autocomplete.LISTENER_ID_WITH_PARAMETERS) == {
        "listener": {"port": None}
    }
    assert await store.get(Autocomplete.LISTENER_ID) == ["listener"]
    rest.get_all_listeners.assert_awaited_once()
    assert await store.get(Autocomplete.LISTENER_TEMPLATE_ID) == ["template"]
    await store.stop()


# Each server event and the completions it must refresh.
_REFRESHING_EVENTS = [
    *(
        (event, Autocomplete.ASSET_ID, "get_all_assets", "resource_id")
        for event in ("ASSET_CREATED", "ASSET_DELETED")
    ),
    *(
        (event, Autocomplete.ARTIFACT_ID, "get_all_artifacts", "resource_id")
        for event in ("ARTIFACT_CREATED", "ARTIFACT_DELETED")
    ),
    *(
        (event, Autocomplete.PAYLOAD_ID, "get_all_payloads", "resource_id")
        for event in ("PAYLOAD_CREATED", "PAYLOAD_DELETED")
    ),
    *(
        (event, Autocomplete.STAGE_ID, "get_all_stages", "stage_id")
        for event in ("STAGE_CREATED", "STAGE_DELETED")
    ),
    *(
        (event, Autocomplete.AGENT_ID, "get_all_agents", "agent_id")
        for event in ("AGENT_REGISTERED", "AGENT_DEREGISTERED", "AGENT_DELETED")
    ),
    *(
        (event, Autocomplete.AGENT_TASK_ID, "get_all_tasks", "task_id")
        for event in ("AGENT_TASKED", "TASK_DELETED")
    ),
    *(
        (event, Autocomplete.CHANNEL_ID, "get_all_channels", "channel_id")
        for event in ("CHANNEL_OPENED", "CHANNEL_DISPOSED")
    ),
    *(
        (event, Autocomplete.LISTENER_ID, "get_all_listeners", "listener_id")
        for event in (
            "LISTENER_CREATED",
            "LISTENER_UPDATED",
            "LISTENER_DELETED",
        )
    ),
    *(
        (
            event,
            Autocomplete.AGENT_GENERATOR_ID,
            "get_all_agent_generators",
            "agent_generator_id",
        )
        for event in (
            "AGENT_GENERATOR_CREATED",
            "AGENT_GENERATOR_UPDATED",
            "AGENT_GENERATOR_DELETED",
        )
    ),
    *(
        (event, Autocomplete.USER_ID, "get_all_users", "user_id")
        for event in ("USER_LOGGED_IN", "USER_LOGGED_OUT")
    ),
]


@pytest.mark.parametrize(
    ("event_type", "sentinel", "fetch_method", "id_key"), _REFRESHING_EVENTS
)
async def test_each_event_refreshes_the_completions_it_affects(
    completion, event_type, sentinel, fetch_method, id_key
):
    store, rest, events, _ = completion
    # Rows carry parameters so sources with a parameter sentinel accept them too.
    getattr(rest, fetch_method).return_value = [
        _row(**{id_key: "before", "parameters": {}})
    ]
    await store.start()
    assert await store.get(sentinel) == ["before"]

    getattr(rest, fetch_method).return_value = [
        _row(**{id_key: "after", "parameters": {}})
    ]
    await events.emit(event_type, {})

    assert await store.get(sentinel) == ["after"]
    await store.stop()


async def test_stop_cancels_all_in_flight_fetches_and_ignores_stale_handlers(
    completion,
):
    store, rest, events, errors = completion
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

    rest.get_all_agents.side_effect = make_fetch("agents")
    rest.get_all_assets.side_effect = make_fetch("assets")
    await store.start()
    stale_handler = events.handlers["AGENT_REGISTERED"]

    agents_get = asyncio.create_task(store.get(Autocomplete.AGENT_ID))
    assets_get = asyncio.create_task(store.get(Autocomplete.ASSET_ID))
    await asyncio.wait_for(both_started.wait(), timeout=1.0)

    await store.stop()

    assert cancelled == {"agents", "assets"}
    await asyncio.gather(agents_get, assets_get, return_exceptions=True)

    await stale_handler(_event("AGENT_REGISTERED"))
    assert await store.get(Autocomplete.AGENT_ID) == []
    rest.get_all_agents.assert_awaited_once()
    errors.assert_not_called()


def test_manages_distinguishes_store_sentinels_from_local_sentinels():
    assert CompletionStore.manages(Autocomplete.ASSET_ID)
    assert CompletionStore.manages(Autocomplete.STAGE_ID)
    assert CompletionStore.manages(Autocomplete.LISTENER_ID_WITH_PARAMETERS)
    assert CompletionStore.manages(Autocomplete.USER_ID)
    assert CompletionStore.manages(Autocomplete.USER_ACCOUNT_ID)
    assert not CompletionStore.manages(Autocomplete.COMMANDS)
    assert not CompletionStore.manages(Autocomplete.CLIENT_SESSION_ID)
    assert not CompletionStore.manages(Autocomplete.TEMPLATE_OPTION)


async def test_user_and_user_account_completion_sources(completion):
    store, rest, events, _ = completion
    rest.get_all_users.return_value = [_row(user_id="user-1")]
    rest.get_all_user_accounts.return_value = [_row(user_account_id="ua-1")]
    await store.start()

    assert await store.get(Autocomplete.USER_ID) == ["user-1"]
    rest.get_all_users.return_value = [
        _row(user_id="user-1"),
        _row(user_id="user-2"),
    ]
    await events.emit("USER_LOGGED_IN", {"user_id": "user-2"})
    assert await store.get(Autocomplete.USER_ID) == ["user-1", "user-2"]

    assert await store.get(Autocomplete.USER_ACCOUNT_ID) == ["ua-1"]
    rest.get_all_user_accounts.return_value = [
        _row(user_account_id="ua-1"),
        _row(user_account_id="ua-2"),
    ]
    store.invalidate(Autocomplete.USER_ACCOUNT_ID)
    assert await store.get(Autocomplete.USER_ACCOUNT_ID) == ["ua-1", "ua-2"]
    await store.stop()


async def test_completions_without_change_events_are_fetched_every_time(completion):
    store, rest, events, _ = completion
    events.forbidden = {"ASSET_CREATED"}
    rest.get_all_assets.return_value = [_row(resource_id="asset-1")]
    await store.start()

    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]
    rest.get_all_assets.return_value = [_row(resource_id="asset-2")]
    assert await store.get(Autocomplete.ASSET_ID) == ["asset-2"]

    # The events of the other sources still arrive, so those stay cached.
    await store.get(Autocomplete.AGENT_ID)
    await store.get(Autocomplete.AGENT_ID)
    rest.get_all_agents.assert_awaited_once()


@pytest.mark.parametrize("watched", [True, False])
async def test_completions_that_may_no_longer_be_listed_are_withdrawn_until_they_may(
    completion, watched
):
    store, rest, events, errors = completion
    if not watched:
        events.forbidden = {"ASSET_CREATED", "ASSET_DELETED"}
    rest.get_all_assets.return_value = [_row(resource_id="asset-1")]
    await store.start()
    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]

    rest.get_all_assets.side_effect = RestAPIOperationError(
        403, "FORBIDDEN_ERROR", "Forbidden", None
    )
    await events.emit("USER_UPDATED")
    assert await store.get(Autocomplete.ASSET_ID) == []
    assert await store.get(Autocomplete.ASSET_ID) == []
    errors.assert_called_once()

    rest.get_all_assets.side_effect = None
    if watched:
        await events.emit("USER_UPDATED")
    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]


@pytest.mark.parametrize(
    ("sentinel", "listing", "id_field"),
    [
        (Autocomplete.ROLE_ID, "get_all_roles", "role_id"),
        (Autocomplete.USER_ACCOUNT_ID, "get_all_user_accounts", "user_account_id"),
        (
            Autocomplete.LISTENER_TEMPLATE_ID,
            "get_all_listener_templates",
            "listener_template_id",
        ),
        (
            Autocomplete.AGENT_TEMPLATE_ID,
            "get_all_agent_templates",
            "agent_template_id",
        ),
        (Autocomplete.REMOTE_PROVIDER_ID, "get_all_remote_providers", "provider_id"),
    ],
)
async def test_completions_that_no_event_reports_on_are_fetched_every_time(
    completion, sentinel, listing, id_field
):
    store, rest, _, _ = completion
    await store.start()

    for identifier in ("first", "second"):
        getattr(rest, listing).return_value = [_row(**{id_field: identifier})]
        assert await store.get(sentinel) == [identifier]


async def test_completions_follow_the_events_the_role_can_read(completion):
    store, rest, events, _ = completion
    rest.get_all_assets.return_value = [_row(resource_id="asset-1")]
    await store.start()
    assert await store.get(Autocomplete.ASSET_ID) == ["asset-1"]

    # Its changes are no longer reported, so it is fetched every time.
    events.forbidden = {"ASSET_CREATED", "ASSET_DELETED"}
    await events.emit("USER_UPDATED")
    for asset_id in ("asset-2", "asset-3"):
        rest.get_all_assets.return_value = [_row(resource_id=asset_id)]
        assert await store.get(Autocomplete.ASSET_ID) == [asset_id]

    # They are reported again, so it is fetched once more and then only after an event.
    events.forbidden = set()
    await events.emit("USER_UPDATED")
    rest.get_all_assets.reset_mock()
    await store.get(Autocomplete.ASSET_ID)
    await store.get(Autocomplete.ASSET_ID)
    rest.get_all_assets.assert_awaited_once()
