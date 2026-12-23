import asyncio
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
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionsServiceShuttingDownError,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import make_app_service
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
            app_service=make_app_service(),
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


# An unload never lets `on_triggered` run during or after `on_teardown`: the hook is
# unsubscribed, then what of its handler is running is waited for, then it tears down.


class _SlowHook(_Hook):
    """Records the order of its calls; `on_triggered` waits on `gate`."""

    def __init__(self, on_teardown=None):
        super().__init__(on_teardown=on_teardown)
        self.gate = asyncio.Event()
        self.calls: list[str] = []

    async def on_triggered(self, event):
        self.calls.append("triggered")
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.calls.append("cancelled")
            raise
        self.calls.append("handled")

    async def on_teardown(self):
        self.calls.append("teardown")
        await super().on_teardown()


@pytest.fixture
def slow_hook(events_service):
    hook = _SlowHook()
    hook._services = SimpleNamespace(events_service=events_service)
    return hook


async def _until(predicate, timeout: float = 2) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0)


async def _hold_in_on_triggered(events_service, hook) -> asyncio.Task:
    trigger = asyncio.create_task(
        events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)
    )
    await _until(lambda: hook.calls == ["triggered"])
    return trigger


async def test_an_unload_waits_for_the_running_handler_before_tearing_down(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)

    unload = asyncio.create_task(
        registry.service.unload_extension(label=slow_hook.label)
    )
    try:
        await asyncio.sleep(0.01)
        assert not unload.done()
        # Unsubscribed already: another event does not reach it.
        await _trigger_all(events_service, EventType.AGENT_REGISTERED)
        assert slow_hook.calls == ["triggered"]

        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await unload
            await trigger
    finally:
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(unload, trigger, return_exceptions=True)

    assert slow_hook.calls == ["triggered", "handled", "teardown"]
    assert _loaded(registry) == []
    assert _subscriptions(events_service, slow_hook) == set()


async def test_an_unload_is_refused_when_the_handler_runs_past_the_timeout(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)
    try:
        async with asyncio.timeout(2):
            with pytest.raises(EventHookTeardownError):
                await registry.service.unload_extension(
                    label=slow_hook.label, timeout=0.01
                )

        # Nothing changed: not torn down, still loaded and subscribed.
        assert slow_hook.calls == ["triggered"]
        assert _loaded(registry) == [slow_hook]
        assert _subscriptions(events_service, slow_hook) == {EventType.AGENT_REGISTERED}
    finally:
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await trigger


async def test_a_forced_unload_cancels_the_handler_running_past_the_timeout_then_tears_down(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)
    try:
        async with asyncio.timeout(2):
            await registry.service.unload_extension(
                label=slow_hook.label, force=True, timeout=0.01
            )
    finally:
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await trigger

    assert slow_hook.calls == ["triggered", "cancelled", "teardown"]
    assert _loaded(registry) == []
    assert _subscriptions(events_service, slow_hook) == set()


async def test_a_forced_unload_goes_ahead_when_teardown_fails(
    registry, events_service, hook_factory
):
    hook = hook_factory(on_teardown=_raise(RuntimeError("teardown failed")))
    await _load(registry, hook)

    await registry.service.unload_extension(label=hook.label, force=True)

    assert _loaded(registry) == []
    assert _subscriptions(events_service, hook) == set()


async def test_a_cancelled_unload_leaves_the_hook_loaded_and_subscribed(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)

    unload = asyncio.create_task(
        registry.service.unload_extension(label=slow_hook.label)
    )
    try:
        await asyncio.sleep(0.01)
        unload.cancel()
        async with asyncio.timeout(2):
            with pytest.raises(asyncio.CancelledError):
                await unload

        assert _loaded(registry) == [slow_hook]
        assert _subscriptions(events_service, slow_hook) == {EventType.AGENT_REGISTERED}
    finally:
        slow_hook.gate.set()
        unload.cancel()
        async with asyncio.timeout(2):
            await asyncio.gather(unload, trigger, return_exceptions=True)


class _EmittingHook(_Hook):
    """Triggers an event it is subscribed to from its own teardown, and awaits it."""

    def __init__(self, events_service: EventsService):
        super().__init__()
        self._events_service = events_service

    async def on_teardown(self):
        await self._events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)


async def test_an_event_the_hook_emits_while_tearing_down_does_not_reach_it(
    registry, events_service
):
    # The trigger is awaited inside the teardown, so the event is dispatched while the
    # teardown runs: only unsubscribing before the teardown keeps it from the hook.
    hook = _EmittingHook(events_service)
    hook._services = SimpleNamespace(events_service=events_service)
    await _load(registry, hook)

    await registry.service.unload_extension(label=hook.label)

    assert hook.triggered == []


class _ResubscribingHook(_SlowHook):
    """Its first `on_triggered` subscribes it to another type once `first_gate` opens."""

    def __init__(self):
        super().__init__()
        self.first_gate = asyncio.Event()

    async def on_triggered(self, event):
        self.calls.append("triggered")
        if len(self.calls) == 1:
            await self.first_gate.wait()
            self.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
        else:
            await self.gate.wait()


async def test_a_cancelled_unload_restores_what_a_running_handler_subscribed_to(
    registry, events_service
):
    # Two invocations run: the first subscribes the hook to another type and returns
    # while the unload waits for the second, then the unload is cancelled. Both types
    # are restored, not only the one subscribed before the unload.
    hook = _ResubscribingHook()
    hook._services = SimpleNamespace(events_service=events_service)
    await _load(registry, hook)
    triggers = [
        asyncio.create_task(
            events_service.trigger_event(event_type=EventType.AGENT_REGISTERED)
        )
        for _ in range(2)
    ]
    await _until(lambda: len(hook.calls) == 2)

    unload = asyncio.create_task(registry.service.unload_extension(label=hook.label))
    try:
        await asyncio.sleep(0.01)
        hook.first_gate.set()
        await asyncio.sleep(0.01)
        assert not unload.done()  # Still waiting for the second invocation.
        unload.cancel()
        async with asyncio.timeout(2):
            with pytest.raises(asyncio.CancelledError):
                await unload

        assert _loaded(registry) == [hook]
        assert _subscriptions(events_service, hook) == {
            EventType.AGENT_REGISTERED,
            EventType.PAYLOAD_CREATED,
        }
    finally:
        hook.first_gate.set()
        hook.gate.set()
        unload.cancel()
        async with asyncio.timeout(2):
            await asyncio.gather(unload, *triggers, return_exceptions=True)


async def test_shutdown_waits_for_a_running_handler_before_tearing_the_hook_down(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)

    shutdown = asyncio.create_task(
        registry.service.shutdown_framework_extensions(timeout=2)
    )
    try:
        await asyncio.sleep(0.01)
        assert not shutdown.done()
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await shutdown
            await trigger
    finally:
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(shutdown, trigger, return_exceptions=True)

    assert slow_hook.calls == ["triggered", "handled", "teardown"]
    assert _subscriptions(events_service, slow_hook) == set()


async def test_shutdown_cancels_a_handler_running_past_the_timeout_then_tears_down(
    registry, events_service, slow_hook
):
    await _load(registry, slow_hook)
    trigger = await _hold_in_on_triggered(events_service, slow_hook)
    try:
        async with asyncio.timeout(1):
            await registry.service.shutdown_framework_extensions(timeout=0.01)
    finally:
        slow_hook.gate.set()
        async with asyncio.timeout(2):
            await trigger

    assert slow_hook.calls == ["triggered", "cancelled", "teardown"]
    assert _subscriptions(events_service, slow_hook) == set()


async def test_a_load_refused_by_shutdown_waits_only_for_the_shutdown_timeout(
    registry, events_service, slow_hook
):
    # The hook is subscribed before its setup runs, so an event can reach it while it
    # is still loading. Shutdown begins meanwhile and gives up waiting for the load.
    setup_gate = asyncio.Event()

    async def on_setup():
        await setup_gate.wait()

    slow_hook.on_setup = on_setup
    load = asyncio.create_task(_load(registry, slow_hook))
    trigger = None
    try:
        await _until(lambda: _subscriptions(events_service, slow_hook))
        trigger = await _hold_in_on_triggered(events_service, slow_hook)
        async with asyncio.timeout(1):
            await registry.service.shutdown_framework_extensions(timeout=0.01)

        setup_gate.set()
        # Refused its commit, it tears itself down, after shutdown's timeout and not the
        # default 5 seconds.
        with pytest.raises(ExtensionsServiceShuttingDownError):
            async with asyncio.timeout(1):
                await load
    finally:
        setup_gate.set()
        slow_hook.gate.set()
        tasks = [t for t in (load, trigger) if t is not None]
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks, return_exceptions=True)

    assert slow_hook.calls == ["triggered", "cancelled", "teardown"]


async def test_shutdown_waits_for_a_refused_load_to_finish_tearing_down(
    registry, events_service, slow_hook
):
    # The load settles while shutdown waits for it, and is refused its commit. Its hook
    # is still handling an event, so its cleanup outlasts shutdown's wait for loads:
    # shutdown still waits for the cleanup before it returns.
    setup_gate = asyncio.Event()

    async def on_setup():
        await setup_gate.wait()

    slow_hook.on_setup = on_setup
    load = asyncio.create_task(_load(registry, slow_hook))
    trigger = None
    shutdown = None
    try:
        await _until(lambda: _subscriptions(events_service, slow_hook))
        trigger = await _hold_in_on_triggered(events_service, slow_hook)
        shutdown = asyncio.create_task(
            registry.service.shutdown_framework_extensions(timeout=0.1)
        )
        await asyncio.sleep(0.05)
        setup_gate.set()

        async with asyncio.timeout(2):
            await shutdown
        calls_at_return = list(slow_hook.calls)
    finally:
        setup_gate.set()
        slow_hook.gate.set()
        tasks = [t for t in (shutdown, load, trigger) if t is not None]
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks, return_exceptions=True)

    assert calls_at_return == ["triggered", "cancelled", "teardown"]
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await load


async def test_shutdown_waits_for_a_refused_load_cleanup_that_winds_down_on_cancel(
    registry, events_service
):
    # A refused hook load's cleanup drains for up to `timeout` and then cancels and
    # waits up to `timeout` more. Even when the load settles partway through shutdown's
    # first wait and its handler winds down on cancellation, shutdown waits for the
    # full cleanup before returning.
    class _SlowWindDownHook(_SlowHook):
        def __init__(self):
            super().__init__()
            self.setup_gate = asyncio.Event()

        async def on_setup(self):
            await self.setup_gate.wait()

        async def on_triggered(self, event):
            self.calls.append("triggered")
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                self.calls.append("cancelling")
                await asyncio.sleep(0.06)  # < timeout=0.1 cancel budget
                self.calls.append("cancelled")
                raise

    hook = _SlowWindDownHook()
    hook._services = SimpleNamespace(events_service=events_service)
    load = asyncio.create_task(_load(registry, hook))
    trigger = None
    shutdown = None
    try:
        await _until(lambda: _subscriptions(events_service, hook))
        trigger = await _hold_in_on_triggered(events_service, hook)
        shutdown = asyncio.create_task(
            registry.service.shutdown_framework_extensions(timeout=0.1)
        )
        await asyncio.sleep(0.05)
        hook.setup_gate.set()

        async with asyncio.timeout(2):
            await shutdown
        calls_at_return = list(hook.calls)
    finally:
        hook.setup_gate.set()
        hook.gate.set()
        tasks = [t for t in (shutdown, load, trigger) if t is not None]
        async with asyncio.timeout(2):
            await asyncio.gather(*tasks, return_exceptions=True)

    assert calls_at_return == ["triggered", "cancelling", "cancelled", "teardown"]
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await load


class _StubbornHook(_SlowHook):
    """Its `on_triggered` ignores the first cancellation, and waits on `gate`.

    Only the first, so the event loop can still cancel it when a test fails.
    """

    async def on_triggered(self, event):
        self.calls.append("triggered")
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.calls.append("ignored cancel")
            await self.gate.wait()
        self.calls.append("handled")


async def test_a_forced_unload_tears_down_regardless_of_a_handler_ignoring_cancellation(
    registry, events_service
):
    hook = _StubbornHook()
    hook._services = SimpleNamespace(events_service=events_service)
    await _load(registry, hook)
    trigger = await _hold_in_on_triggered(events_service, hook)
    try:
        async with asyncio.timeout(1):
            await registry.service.unload_extension(
                label=hook.label, force=True, timeout=0.01
            )
    finally:
        hook.gate.set()
        async with asyncio.timeout(2):
            await trigger

    # Cancelled, waited for once more, then torn down while it still ran.
    assert hook.calls[:3] == ["triggered", "ignored cancel", "teardown"]
    assert _loaded(registry) == []


class _ResubscribeOnCancelHook(_SlowHook):
    """Subscribes itself to another type while its cancelled handler winds down."""

    async def on_triggered(self, event):
        self.calls.append("triggered")
        try:
            await self.gate.wait()
        except asyncio.CancelledError:
            self.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
            raise


async def test_a_forced_unload_undoes_a_subscription_made_while_the_handler_is_cancelled(
    registry, events_service
):
    hook = _ResubscribeOnCancelHook()
    hook._services = SimpleNamespace(events_service=events_service)
    await _load(registry, hook)
    trigger = await _hold_in_on_triggered(events_service, hook)
    try:
        async with asyncio.timeout(2):
            await registry.service.unload_extension(
                label=hook.label, force=True, timeout=0.01
            )
            await trigger
    finally:
        hook.gate.set()
        async with asyncio.timeout(2):
            await asyncio.gather(trigger, return_exceptions=True)

    assert _loaded(registry) == []
    assert _subscriptions(events_service, hook) == set()


async def test_a_forced_unload_leaves_no_subscription_added_during_teardown(
    registry, events_service
):
    class _StubbornResubDuringTeardown(_SlowHook):
        def __init__(self):
            super().__init__()
            self.teardown_entered = asyncio.Event()
            self.resubscribed = asyncio.Event()

        async def on_triggered(self, event):
            self.calls.append("triggered")
            try:
                await self.gate.wait()
            except asyncio.CancelledError:
                await self.teardown_entered.wait()
                self.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
                self.resubscribed.set()

        async def on_teardown(self):
            self.teardown_entered.set()
            await asyncio.wait_for(self.resubscribed.wait(), timeout=2)

    hook = _StubbornResubDuringTeardown()
    hook._services = SimpleNamespace(events_service=events_service)
    await _load(registry, hook)
    trigger = await _hold_in_on_triggered(events_service, hook)
    try:
        async with asyncio.timeout(2):
            await registry.service.unload_extension(
                label=hook.label, force=True, timeout=0.01
            )
            await trigger
    finally:
        hook.gate.set()
        hook.teardown_entered.set()
        hook.resubscribed.set()
        async with asyncio.timeout(2):
            await asyncio.gather(trigger, return_exceptions=True)

    assert _loaded(registry) == []
    assert _subscriptions(events_service, hook) == set()


@pytest.mark.parametrize(
    "how",
    ["unload", "forced_unload_after_error", "shutdown", "shutdown_after_error"],
)
async def test_a_subscription_added_by_teardown_is_removed(
    registry, events_service, hook_factory, how
):
    def _resubscribe(hook):
        hook.subscribe_to_event_type(EventType.PAYLOAD_CREATED)
        if how.endswith("_after_error"):
            raise RuntimeError("teardown failed")

    hook = hook_factory(on_teardown=_resubscribe)
    await _load(registry, hook)

    if how == "unload":
        await registry.service.unload_extension(label=hook.label)
    elif how == "forced_unload_after_error":
        await registry.service.unload_extension(label=hook.label, force=True)
    else:
        await registry.service.shutdown_framework_extensions(timeout=1)

    assert _loaded(registry) == []
    assert _subscriptions(events_service, hook) == set()
