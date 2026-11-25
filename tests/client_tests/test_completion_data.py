import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from consortium.client.completion_data import CompletionDataProvider
from consortium.client.exceptions.rest_api_exceptions import RestAPIOperationError
from consortium.client.repl_interface.autocompletes import Autocomplete

pytestmark = pytest.mark.anyio


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class _Events:
    def __init__(self):
        self.handlers = {}
        self.on_subscribe = None

    async def subscribe(self, event_handlers):
        for event_type, handler in event_handlers.items():
            self.handlers[event_type] = handler
            if self.on_subscribe is not None:
                await self.on_subscribe(event_type)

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
    provider = CompletionDataProvider(rest)
    return provider, rest, events


async def test_initial_loading_does_not_wait_for_optional_rest(completion):
    provider, rest, events = completion
    fetching = asyncio.Event()
    release = asyncio.Event()

    async def fetch():
        fetching.set()
        await release.wait()
        return [{"resource_id": "asset"}]

    rest.get_all_assets.side_effect = fetch
    view = provider.create_view(["assets"], Mock(), Mock())
    await view.start(events.subscribe)
    await fetching.wait()
    assert provider.resolutions(["assets"])[Autocomplete.ASSET_ID] == []
    release.set()
    await view.wait_idle()
    assert provider.resolutions(["assets"])[Autocomplete.ASSET_ID] == ["asset"]
    await view.close()


async def test_subscription_ack_events_trigger_reconciliation(completion):
    provider, rest, events = completion
    rest.get_all_assets.return_value = [{"resource_id": "asset"}]

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            await events.emit(event_type, {"resource_id": "asset"})

    events.on_subscribe = during_subscribe
    view = provider.create_view(["assets"], Mock(), Mock())
    await view.start(events.subscribe)
    await view.wait_idle()
    assert provider.resolutions(["assets"])[Autocomplete.ASSET_ID] == ["asset"]
    await view.close()


async def test_partial_subscription_create_delete_gap_does_not_resurrect_ids(
    completion,
):
    provider, rest, events = completion

    async def during_subscribe(event_type):
        if event_type == "ASSET_CREATED":
            rest.get_all_assets.return_value = [{"resource_id": "temporary"}]
            await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
            rest.get_all_assets.return_value = []
            await events.emit("ASSET_DELETED", {"resource_id": "temporary"})

    events.on_subscribe = during_subscribe
    view = provider.create_view(["assets"], Mock(), Mock())
    await view.start(events.subscribe)
    await view.wait_idle()
    assert provider.rows("assets") == []
    # A queued earlier create callback also fetches current state instead of replaying data.
    await events.emit("ASSET_CREATED", {"resource_id": "temporary"})
    await view.wait_idle()
    assert provider.rows("assets") == []
    await view.close()


async def test_events_during_snapshot_fetch_force_another_snapshot(completion):
    provider, rest, events = completion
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
    view = provider.create_view(["agents"], Mock(), Mock())
    await view.start(events.subscribe)
    await fetching.wait()
    await events.emit("AGENT_DELETED", {"agent_id": "deleted"})
    release.set()
    await view.wait_idle()
    assert calls == 2
    assert provider.rows("agents") == []
    await view.close()


async def test_event_bursts_coalesce_into_one_refresh(completion):
    provider, rest, events = completion
    view = provider.create_view(["assets"], Mock(), Mock())
    await view.start(events.subscribe)
    await view.wait_idle()
    rest.get_all_assets.reset_mock()
    for index in range(20):
        await events.emit("ASSET_CREATED", {"resource_id": str(index)})
    await view.wait_idle()
    rest.get_all_assets.assert_awaited_once()
    await view.close()


async def test_fetch_failures_retain_prior_snapshot_and_report_the_cause(completion):
    provider, rest, events = completion
    rest.get_all_agents.return_value = [{"agent_id": "existing"}]
    first = provider.create_view(["agents"], Mock(), Mock())
    await first.start(events.subscribe)
    await first.wait_idle()
    await first.close()
    error = RestAPIOperationError(503, "UNAVAILABLE", "Try later", None)
    rest.get_all_agents.side_effect = error
    on_error = Mock()
    view = provider.create_view(["agents"], Mock(), on_error)
    await view.start(events.subscribe)
    await view.wait_idle()
    assert provider.rows("agents") == [{"agent_id": "existing"}]
    on_error.assert_called_once_with("agents", error)
    await view.close()


async def test_failure_of_one_collection_does_not_skip_other_collections(completion):
    provider, rest, events = completion
    rest.get_all_assets.side_effect = RestAPIOperationError(
        403, "FORBIDDEN", "Denied", None
    )
    rest.get_all_artifacts.return_value = [{"resource_id": "artifact"}]
    errors = Mock()
    view = provider.create_view(["assets", "artifacts"], Mock(), errors)
    await view.start(events.subscribe)
    await view.wait_idle()
    assert provider.rows("assets") == []
    assert provider.rows("artifacts") == [{"resource_id": "artifact"}]
    assert errors.call_args.args[0] == "assets"
    await view.close()


@pytest.mark.parametrize("invalid", [[{}], [{"agent_id": None}], [None], None])
async def test_malformed_completion_snapshots_are_reported_without_publication(
    completion, invalid
):
    provider, rest, events = completion
    rest.get_all_agents.return_value = invalid
    errors = Mock()
    view = provider.create_view(["agents"], Mock(), errors)
    await view.start(events.subscribe)
    await view.wait_idle()
    assert not provider.has_snapshot("agents")
    errors.assert_called_once()
    await view.close()


async def test_listener_parameters_and_template_ids_share_the_provider(completion):
    provider, rest, events = completion
    rest.get_all_listeners.return_value = [
        {"listener_id": "listener", "parameters": {"port": 80}}
    ]
    rest.get_all_listener_templates.return_value = [
        {"listener_template_id": "template"}
    ]
    view = provider.create_view(["listeners", "listener_templates"], Mock(), Mock())
    await view.start(events.subscribe)
    await view.wait_idle()
    resolutions = provider.resolutions(["listeners", "listener_templates"])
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
    await view.close()


async def test_agent_and_task_lifecycle_subscriptions_are_complete(completion):
    provider, rest, events = completion
    view = provider.create_view(["agents", "tasks"], Mock(), Mock())
    await view.start(events.subscribe)
    await view.wait_idle()
    assert {
        "AGENT_REGISTERED",
        "AGENT_DELETED",
        "AGENT_TASKED",
        "TASK_DELETED",
    } <= events.handlers.keys()
    rest.get_all_agents.return_value = [{"agent_id": "new"}]
    await events.emit("AGENT_REGISTERED")
    await view.wait_idle()
    assert provider.resolutions(["agents"])[Autocomplete.AGENT_ID] == ["new"]
    rest.get_all_agents.return_value = []
    await events.emit("AGENT_DELETED")
    await view.wait_idle()
    assert provider.resolutions(["agents"])[Autocomplete.AGENT_ID] == []
    await view.close()


async def test_closing_a_view_cancels_refresh_and_ignores_queued_events(completion):
    provider, rest, events = completion
    fetching = asyncio.Event()
    cancelled = asyncio.Event()

    async def fetch():
        fetching.set()
        try:
            await asyncio.Future()
        finally:
            cancelled.set()

    rest.get_all_agents.side_effect = fetch
    on_change = Mock()
    on_error = Mock()
    view = provider.create_view(["agents"], on_change, on_error)
    await view.start(events.subscribe)
    await fetching.wait()
    await view.close()
    assert cancelled.is_set()
    await events.emit("AGENT_REGISTERED")
    await view.wait_idle()
    rest.get_all_agents.assert_awaited_once()
    on_change.assert_not_called()
    on_error.assert_not_called()
