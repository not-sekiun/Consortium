import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.event_hooks import BaseEventHook, EventType
from consortium.framework.signal_exceptions.event_hooks_signal_exceptions import (
    EventHookSetupError as EventHookSetupSignalError,
)
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    EventHookSetupError,
    EventHookTeardownError,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.extension_kinds.event_hook_kind import EventHookKind
from consortium.server.services.extension_registry_services.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions_service import ExtensionsService
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]

# A real extensions service with the event hook kind, on a real EventsService, loading
# event hooks defined here. What a hook is subscribed to is read back from the events service, and checked
# by triggering events.


class _Hook(BaseEventHook):
    label = "tests.registry_hook"
    name = "Registry Hook"
    description = "Event hook for the event hook registry tests."
    version = "0.1.0"
    authors = {"test"}
    event_types = {EventType.AGENT_REGISTERED}

    def __init__(self, on_setup=None, on_teardown=None):
        super().__init__()
        self.triggered = []
        self._setup = on_setup
        self._teardown = on_teardown

    async def on_setup(self):
        if self._setup:
            self._setup(self)

    async def on_teardown(self):
        if self._teardown:
            self._teardown(self)

    async def on_triggered(self, event):
        self.triggered.append(event.event_type)


def _raise(exception):
    def _hook(_):
        raise exception

    return _hook


@pytest.fixture
def events_service():
    return EventsService()


@pytest.fixture
def registry(events_service):
    kind = EventHookKind(events_service=events_service)
    return SimpleNamespace(
        kind=kind,
        service=ExtensionsService(
            kinds=[kind],
            registry=ExtensionRegistry(),
            release_service=ReleaseService(
                release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
            ),
            paths_service=make_mock_paths_service(),
            get_extension_services=MagicMock(),
            extensions_directory=_CONSORTIUM_ROOT,
        ),
    )


async def _load(registry, hook):
    return await registry.service.load_extension(loaded=hook, kind=registry.kind)


def _loaded(registry) -> list[_Hook]:
    return registry.service.get_extensions(registry.kind)


@pytest.fixture
def hook_factory(events_service):
    def _make(**hooks) -> _Hook:
        hook = _Hook(**hooks)
        # What the loader binds: hooks subscribe at runtime through the events service.
        hook._services = SimpleNamespace(events_service=events_service)
        return hook

    return _make


def _subscriptions(events_service, hook) -> set[EventType]:
    return set(
        events_service.get_event_types_from_registered_event_handler(
            event_handler=hook.on_triggered
        )
    )


async def _trigger_all(events_service, *event_types):
    for event_type in event_types:
        await events_service.trigger_event(event_type=event_type, message="", data={})


async def test_a_loaded_hook_receives_its_declared_and_runtime_subscriptions(
    registry, events_service, hook_factory
):
    # Declared types are registered before on_setup runs, so subscriptions changed from
    # on_setup apply on top of them: here it drops its declared type and adds another.
    def _resubscribe(hook):
        hook.unsubscribe_from_event_type(EventType.AGENT_REGISTERED)
        hook.subscribe_to_event_type(EventType.PAYLOAD_CREATED)

    hook = hook_factory(on_setup=_resubscribe)

    await _load(registry, hook)
    await _trigger_all(
        events_service,
        EventType.AGENT_REGISTERED,
        EventType.PAYLOAD_CREATED,
        EventType.AGENT_DELETED,
    )

    assert hook.triggered == [EventType.PAYLOAD_CREATED]


@pytest.mark.parametrize(
    "error",
    [EventHookSetupSignalError(message="bad config"), RuntimeError("setup failed")],
    ids=["signal", "unhandled"],
)
async def test_a_hook_that_fails_setup_is_not_loaded_or_subscribed(
    registry, events_service, hook_factory, error
):
    hook = hook_factory(on_setup=_raise(error))

    with pytest.raises(EventHookSetupError):
        await _load(registry, hook)

    assert _loaded(registry) == []
    assert _subscriptions(events_service, hook) == set()


async def test_an_unloaded_hook_is_unsubscribed(registry, events_service, hook_factory):
    hook = hook_factory()
    await _load(registry, hook)

    await registry.service.unload_extension(label=hook.label)
    await _trigger_all(events_service, EventType.AGENT_REGISTERED)

    assert _loaded(registry) == []
    assert hook.triggered == []


async def test_a_hook_that_fails_teardown_stays_loaded_and_subscribed(
    registry, events_service, hook_factory
):
    hook = hook_factory(on_teardown=_raise(RuntimeError("teardown failed")))
    await _load(registry, hook)

    with pytest.raises(EventHookTeardownError):
        await registry.service.unload_extension(label=hook.label)

    assert _loaded(registry) == [hook]
    assert _subscriptions(events_service, hook) == {EventType.AGENT_REGISTERED}
