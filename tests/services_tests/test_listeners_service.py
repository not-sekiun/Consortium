import asyncio
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import EventType, State
from consortium.api.models.listener_models import ListenerModel
from consortium.framework._core.runnables import runnable_life_cycle
from consortium.framework.framework_exceptions.listeners_framework_exceptions import (
    ListenerAlreadyRunningError,
    ListenerStartError,
    ListenerStopError,
)
from consortium.framework.listeners import (
    BaseListener,
    BaseListenerTemplate,
)
from consortium.framework.options import SingleValueOption
from consortium.framework.signal_exceptions import (
    ListenerRuntimeError as SignalListenerRuntimeError,
)
from consortium.server.exceptions.service_exceptions.listeners_service_exceptions import (
    InvalidListenerParameterValueError,
)
from consortium.server.services.listeners_service import ListenersService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


class _RuntimeErrorListener(BaseListener):
    async def on_running(self) -> None:
        raise SignalListenerRuntimeError(
            message="Socket bind failed.",
            detail={"port": 8080},
        )


class _CustomOnErroredListener(_RuntimeErrorListener):
    """Overrides `on_errored` without calling `super().on_errored(error)`."""

    async def on_errored(self, error) -> None:
        self.environment.custom_on_errored_called = True


class _FailingOnErroredListener(_RuntimeErrorListener):
    """Raises an unhandled exception from `on_errored`."""

    async def on_errored(self, error) -> None:
        raise RuntimeError("on_errored crashed")


class _FatalListener(BaseListener):
    async def on_running(self) -> None:
        raise ValueError("unhandled crash")


class _ListenerTemplate(BaseListenerTemplate):
    label = "consortium.listeners.runtime_error_test"
    name = "Runtime Error Test Listener"
    description = "Template for testing LISTENER_RUNTIME_ERRORED events."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    listener = _RuntimeErrorListener
    listener_type = "runtime_error_listener_type"
    options = set()

    def resolve_listener_endpoint(self, parameters: dict) -> str:
        return "http://127.0.0.1:8080"


class _CustomOnErroredTemplate(_ListenerTemplate):
    label = "consortium.listeners.custom_on_errored_test"
    listener = _CustomOnErroredListener


class _FailingOnErroredTemplate(_ListenerTemplate):
    label = "consortium.listeners.failing_on_errored_test"
    listener = _FailingOnErroredListener


class _FatalTemplate(_ListenerTemplate):
    label = "consortium.listeners.fatal_test"
    listener = _FatalListener


class _CompletingListener(BaseListener):
    async def on_running(self) -> None:
        pass


class _CompletingTemplate(_ListenerTemplate):
    listener = _CompletingListener


class _SlowHooksListener(BaseListener):
    async def on_started(self) -> None:
        await self.environment.go_on.wait()

    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_stopped(self) -> None:
        await self.environment.go_on.wait()


class _SlowHooksTemplate(_ListenerTemplate):
    listener = _SlowHooksListener


class _StuckInHookListener(BaseListener):
    async def on_running(self) -> None:
        await self.stop_event.wait()

    async def on_stopped(self) -> None:
        await asyncio.Event().wait()


class _StuckInRunListener(BaseListener):
    async def on_running(self) -> None:
        await asyncio.Event().wait()


class _IgnoringItsCancellationListener(BaseListener):
    async def on_running(self) -> None:
        while not self.environment.go_on.is_set():
            try:
                await self.environment.go_on.wait()
            except asyncio.CancelledError:
                pass


class _IgnoringItsCancellationTemplate(_ListenerTemplate):
    listener = _IgnoringItsCancellationListener


class _StuckInHookTemplate(_ListenerTemplate):
    listener = _StuckInHookListener


class _StuckInRunTemplate(_ListenerTemplate):
    listener = _StuckInRunListener


def _make_template(template_cls: type[BaseListenerTemplate]) -> BaseListenerTemplate:
    template = template_cls()
    agents_service = MagicMock()
    agents_service.get_all_agents.return_value = []
    template._services = make_extension_services(agents_service=agents_service)
    return template


def _make_service(
    template: BaseListenerTemplate,
) -> tuple[ListenersService, RecordingEventsService]:
    templates_service = MagicMock(
        spec=["get_listener_template_by_listener_template_id"]
    )
    templates_service.get_listener_template_by_listener_template_id.return_value = (
        template
    )
    events_service = RecordingEventsService()
    return (
        ListenersService(
            listener_templates_service=templates_service,
            events_service=events_service,
        ),
        events_service,
    )


async def test_listener_runtime_error_emits_event_with_errored_payload():
    template = _make_template(_ListenerTemplate)
    service, events_service = _make_service(template)

    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(),
        parameters={},
        name="err-listener",
    )
    await service.start_listener_by_listener_id(listener.listener_id)
    await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert listener.status.state is State.ERRORED
    errored_events = events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED)
    assert len(errored_events) == 1
    event = errored_events[0]
    assert "Socket bind failed." in event.message
    model = ListenerModel.model_validate(event.data)
    assert str(model.listener_id) == str(listener.listener_id)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "LISTENER_RUNTIME_ERROR"
    assert model.status.error.detail == {"port": 8080}
    assert any(
        entry.event_type == "FAILURE" and "Socket bind failed." in entry.message
        for entry in model.event_log.entries
    )


async def test_listener_runtime_error_event_fires_when_on_errored_is_overridden():
    template = _make_template(_CustomOnErroredTemplate)
    service, events_service = _make_service(template)

    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    await service.start_listener_by_listener_id(listener.listener_id)
    await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert listener.environment.custom_on_errored_called is True
    errored_events = events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED)
    assert len(errored_events) == 1
    model = ListenerModel.model_validate(errored_events[0].data)
    assert model.status.state is State.ERRORED


async def test_listener_runtime_error_event_fires_with_errored_state_even_if_on_errored_crashes():
    template = _make_template(_FailingOnErroredTemplate)
    service, events_service = _make_service(template)

    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    await service.start_listener_by_listener_id(listener.listener_id)
    await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert listener.status.state is State.FATAL
    errored_events = events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED)
    assert len(errored_events) == 1
    model = ListenerModel.model_validate(errored_events[0].data)
    assert model.status.state is State.ERRORED
    assert model.status.error is not None
    assert model.status.error.code == "LISTENER_RUNTIME_ERROR"


async def test_added_listener_emits_runtime_error_on_repeated_runs_until_removed():
    template = _make_template(_ListenerTemplate)
    service, events_service = _make_service(template)
    listener = template.create_listener(parameters={})
    service.add_listener(listener)

    for expected_count in (1, 2):
        await service.start_listener_by_listener_id(listener.listener_id)
        await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
        await flush_background_tasks()
        assert (
            len(events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED))
            == expected_count
        )

    service.remove_listener_by_listener_id(listener.listener_id)
    await listener.start()
    await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
    await flush_background_tasks()
    assert len(events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED)) == 2


@pytest.mark.parametrize(
    ("template_cls", "event_type", "state", "message"),
    [
        (_FatalTemplate, EventType.LISTENER_FATAL, State.FATAL, "unhandled crash"),
        (
            _CompletingTemplate,
            EventType.LISTENER_COMPLETED,
            State.COMPLETED,
            "Completed listener",
        ),
    ],
)
async def test_a_listener_that_crashes_or_completes_emits_its_event(
    template_cls, event_type, state, message
):
    service, events_service = _make_service(_make_template(template_cls))

    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(),
        parameters={},
    )
    await service.start_listener_by_listener_id(listener.listener_id)
    await asyncio.wait_for(listener.wait_until_stopped(), timeout=5)
    await flush_background_tasks()

    assert events_service.events_of_type(EventType.LISTENER_RUNTIME_ERRORED) == []
    [event] = events_service.events_of_type(event_type)
    assert message in event.message
    assert ListenerModel.model_validate(event.data).status.state is state


class _IgnoresItsStopTemplate(_CompletingTemplate):
    class _IgnoresItsStop(_CompletingTemplate.listener):
        async def on_running(self):
            await asyncio.Event().wait()

    listener = _IgnoresItsStop


# Removed, nothing could end its run any more, which may hold a port.
async def test_a_stopped_listener_whose_run_goes_on_is_not_changed_or_removed():
    service, _ = _make_service(_make_template(_IgnoresItsStopTemplate))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(), parameters={}
    )
    listener_id = listener.listener_id
    await service.start_listener_by_listener_id(listener_id, blocking=True)
    await service.stop_listener_by_listener_id(listener_id)
    assert listener.status.state is State.STOPPED

    with pytest.raises(ListenerAlreadyRunningError):
        service.remove_listener_by_listener_id(listener_id)
    with pytest.raises(ListenerAlreadyRunningError):
        service.update_listener_by_listener_id(listener_id, parameters={})

    await service.cancel_listener_by_listener_id(listener_id)
    service.remove_listener_by_listener_id(listener_id)


# Changed or removed while on_started() or on_stopped() works, it would go on with its old
# parameters, or run without being registered.
@pytest.mark.parametrize("state", [State.STARTED, State.STOPPING])
async def test_a_listener_that_is_starting_or_stopping_is_not_changed_or_removed(state):
    service, _ = _make_service(_make_template(_SlowHooksTemplate))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(), parameters={}
    )
    listener_id = listener.listener_id
    if state is State.STOPPING:
        listener.environment.go_on = asyncio.Event()
        listener.environment.go_on.set()
        await service.start_listener_by_listener_id(listener_id, blocking=True)
    listener.environment.go_on = asyncio.Event()
    operation = asyncio.create_task(
        service.start_listener_by_listener_id(listener_id)
        if state is State.STARTED
        else service.stop_listener_by_listener_id(listener_id)
    )
    await asyncio.sleep(0)
    assert listener.status.state is state

    with pytest.raises(ListenerAlreadyRunningError):
        service.remove_listener_by_listener_id(listener_id)
    with pytest.raises(ListenerAlreadyRunningError):
        service.update_listener_by_listener_id(listener_id, parameters={})

    listener.environment.go_on.set()
    await asyncio.wait_for(operation, timeout=5)
    if state is State.STARTED:
        await listener.wait_until_started()
        await service.stop_listener_by_listener_id(listener_id, blocking=True)
    service.remove_listener_by_listener_id(listener_id)


# `state` is the one it is left in: the stop itself did not happen, or only its run goes on.
@pytest.mark.parametrize(
    ("template", "state"),
    [(_StuckInHookTemplate, State.RUNNING), (_StuckInRunTemplate, State.STOPPED)],
)
async def test_a_listener_that_does_not_stop_in_time_can_be_cancelled(
    template, state, monkeypatch
):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(runnable_life_cycle, "_TRANSITION_TIMEOUT_SECONDS", 0.1)
    service, _ = _make_service(_make_template(template))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(), parameters={}
    )
    listener_id = listener.listener_id

    async with asyncio.timeout(5):
        await service.start_listener_by_listener_id(listener_id, blocking=True)
        with pytest.raises(ListenerStopError):
            await service.stop_listener_by_listener_id(listener_id, blocking=True)
        assert listener.status.state is state

        await service.cancel_listener_by_listener_id(listener_id, blocking=True)
        # Would wait for a run that still goes on.
        await service.start_listener_by_listener_id(listener_id, blocking=True)
        await service.cancel_listener_by_listener_id(listener_id, blocking=True)


async def test_a_listener_that_does_not_start_in_time_can_be_started_again(monkeypatch):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(runnable_life_cycle, "_TRANSITION_TIMEOUT_SECONDS", 0.1)
    service, _ = _make_service(_make_template(_SlowHooksTemplate))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(), parameters={}
    )
    listener.environment.go_on = asyncio.Event()

    async with asyncio.timeout(5):
        with pytest.raises(ListenerStartError):
            await service.start_listener_by_listener_id(listener.listener_id)
        assert listener.status.state is State.INITIALIZED

        listener.environment.go_on.set()
        await service.start_listener_by_listener_id(listener.listener_id, blocking=True)
        await service.stop_listener_by_listener_id(listener.listener_id, blocking=True)


async def test_a_cancel_does_not_wait_forever_for_a_run_that_ignores_it(monkeypatch):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(runnable_life_cycle, "_TRANSITION_TIMEOUT_SECONDS", 0.1)
    service, _ = _make_service(_make_template(_IgnoringItsCancellationTemplate))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(), parameters={}
    )
    listener.environment.go_on = asyncio.Event()

    async with asyncio.timeout(5):
        await service.start_listener_by_listener_id(listener.listener_id, blocking=True)
        with pytest.raises(ListenerStopError):
            await service.cancel_listener_by_listener_id(listener.listener_id)

        # It settles once the run ends.
        listener.environment.go_on.set()
        await listener.wait_until_stopped()
        assert listener.status.state is State.CANCELLED


async def test_updating_listener_rejects_none_for_optional_option_with_default():
    class _OptionalDefaultsTemplate(_CompletingTemplate):
        label = "tests.optional_defaults_listener"
        options = {
            SingleValueOption(
                "with_default", required=False, default_value=1.0, value_type=float
            ),
            SingleValueOption(
                "without_default", required=False, default_value=None, value_type=str
            ),
        }

    service, _ = _make_service(_make_template(_OptionalDefaultsTemplate))
    listener = service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=uuid.uuid4(),
        parameters={"without_default": "initial"},
    )

    updated = service.update_listener_by_listener_id(
        listener.listener_id,
        parameters={"without_default": None},
    )
    assert updated.parameters == {"with_default": 1.0, "without_default": None}

    with pytest.raises(InvalidListenerParameterValueError):
        service.update_listener_by_listener_id(
            listener.listener_id,
            parameters={"with_default": None},
        )
