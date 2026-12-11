import asyncio
import inspect
from collections.abc import Callable

import pytest
from packaging import requirements, specifiers, version

from consortium.framework._core.components import (
    ComponentLifeCycle,
    ComponentLifeCycleExceptions,
    ComponentLifeCyclePhase,
    State,
)
from consortium.framework._core.components.component_status import Status
from consortium.framework._core.extensions import (
    ExtensionMetadata,
    ExtensionMetadataModel,
)
from consortium.framework._core.framework_exceptions import (
    extensions_framework_exceptions as frmwrk_excs,
)
from consortium.framework.signal_exceptions import (
    _component_signal_exceptions as sig_excs,
)

pytestmark = pytest.mark.anyio

# Upper bound for any await that is expected to complete promptly. Kept small so that a
# contract violation surfaces as a fast failure instead of a hung test session.
_TIMEOUT = 0.5

# Every state that is not RUNNING, used to prove the `stop()`/`cancel()` guards.
_NON_RUNNING_STATES = [state for state in State if state is not State.RUNNING]

# States a component can come to rest in once its runtime loop has finished.
_TERMINAL_STATES = [
    State.COMPLETED,
    State.STOPPED,
    State.CANCELLED,
    State.ERRORED,
    State.FATAL,
]


def _fatal_error(
    underlying_exception: Exception | None = None,
) -> frmwrk_excs.ComponentFatalError:
    return frmwrk_excs.ComponentFatalError(
        component_str="test-component",
        operation="start",
        phase=str(ComponentLifeCyclePhase.START),
        underlying_exception=underlying_exception or ValueError("fatal error"),
    )


# The error type a status carries in each of its two error states. FATAL carries a
# ComponentFatalError and ERRORED a ComponentRuntimeError, so a helper that stands in for
# "whatever error this state requires" has to pick by state.
def _error_for_state(state: State) -> frmwrk_excs.ComponentOperationError | None:
    if state is State.FATAL:
        return _fatal_error()
    if state is State.ERRORED:
        return frmwrk_excs.ComponentRuntimeError(
            component_str="test-component",
            error_message="runtime error",
            detail={},
        )
    return None


# Build a zero argument callable that raises `exc`, for use as a hook behaviour.
def _raises(exc: BaseException) -> Callable[[], None]:
    def _behaviour() -> None:
        raise exc

    return _behaviour


# Yield control to the event loop enough times for a pending runtime loop task to make
# progress. Used where the contract deliberately does not synchronise.
async def _settle(iterations: int = 10) -> None:
    for _ in range(iterations):
        await asyncio.sleep(0)


# A concrete life cycle whose every hook records that it ran and then executes an
# optional per test behaviour. Behaviours are plain callables; if one returns an
# awaitable it is awaited, so `component.stop_event.wait` can be installed directly to
# model a long running component.
class _RecordingComponent(ComponentLifeCycle):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.behaviours: dict[str, Callable[[], object]] = {}
        self.errored_with: list[frmwrk_excs.ComponentRuntimeError] = []
        self.fatal_calls: list[tuple[BaseException, ComponentLifeCyclePhase]] = []

    def __str__(self) -> str:
        return "test-component"

    async def _dispatch(self, hook: str) -> None:
        self.calls.append(hook)
        behaviour = self.behaviours.get(hook)
        if behaviour is None:
            return
        result = behaviour()
        if inspect.isawaitable(result):
            await result

    async def on_started(self) -> None:
        await self._dispatch("on_started")

    async def on_running(self) -> None:
        await self._dispatch("on_running")

    async def on_completed(self) -> None:
        await self._dispatch("on_completed")

    async def on_stopped(self) -> None:
        await self._dispatch("on_stopped")

    async def on_cancelled(self) -> None:
        await self._dispatch("on_cancelled")

    async def on_errored(self, error: frmwrk_excs.ComponentRuntimeError) -> None:
        self.errored_with.append(error)
        await self._dispatch("on_errored")

    async def on_fatal(
        self,
        exc: Exception,
        phase: ComponentLifeCyclePhase,
    ) -> None:
        self.fatal_calls.append((exc, phase))
        await self._dispatch("on_fatal")


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def component() -> _RecordingComponent:
    return _RecordingComponent()


# A component whose `on_running()` blocks until a stop is requested, i.e. the long
# running shape of a component rather than the finite unit of work shape.
@pytest.fixture
def blocking_component() -> _RecordingComponent:
    instance = _RecordingComponent()
    instance.behaviours["on_running"] = instance.stop_event.wait
    return instance


async def _bring_to_running(instance: _RecordingComponent) -> None:
    await instance.start()
    await asyncio.wait_for(instance.wait_until_started(), timeout=_TIMEOUT)
    assert instance.status.state is State.RUNNING


# Force a status onto a component without going through the life cycle. Used only by the
# precondition guard tests, which must be independent of whether the paths that normally
# produce those states are themselves working.
def _force_state(instance: _RecordingComponent, state: State) -> None:
    instance.status.state = state
    instance.status.error = _error_for_state(state)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


# REGRESSION (fatal case): to_json() used to gate serialization on ComponentRuntimeError
# alone. A ComponentFatalError is a sibling of that class, not a subclass, so a FATAL
# component serialized as an error-less failure and clients were never told why it died.
@pytest.mark.parametrize(
    ("on_running", "expected_state"),
    [
        (None, State.COMPLETED),
        (
            sig_excs.ComponentRuntimeError(message="lost", detail={"code": 7}),
            State.ERRORED,
        ),
        (ValueError("boom"), State.FATAL),
    ],
    ids=["no-error", "runtime-error", "fatal-error"],
)
async def test_status_to_json_serializes_the_error_a_component_ended_with(
    component: _RecordingComponent,
    on_running: Exception | None,
    expected_state: State,
):
    if on_running is not None:
        component.behaviours["on_running"] = _raises(on_running)

    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    error = component.status.error
    assert component.status.state is expected_state
    assert component.status.to_json() == {
        "state": str(expected_state),
        "error": None
        if error is None
        else {"code": error.code, "message": error.message, "detail": error.detail},
    }


def test_status_to_json_ignores_a_foreign_error_object():
    status = Status()
    status.error = ValueError("not a component runtime error")

    assert status.to_json()["error"] is None


# An exception carrying no message renders as its bare type. Formatting it the usual way
# would leave a dangling "ValueError: " that reads as truncated output.
def test_fatal_error_omits_the_colon_for_an_empty_underlying_message():
    error = _fatal_error(underlying_exception=ValueError())

    assert error.message.endswith("ValueError")
    assert error.detail == {
        "type": "ValueError",
        "message": "",
        "phase": str(ComponentLifeCyclePhase.START),
    }


# ---------------------------------------------------------------------------
# start()
# ---------------------------------------------------------------------------


async def test_start_transitions_to_started_then_running(
    blocking_component: _RecordingComponent,
):
    await blocking_component.start()

    # CONTRACT: start() is deliberately not synchronising. The runtime loop task has not
    # taken its first step yet, so the component is STARTED and not yet RUNNING.
    assert blocking_component.status.state is State.STARTED
    assert blocking_component.calls == ["on_started"]

    await asyncio.wait_for(blocking_component.wait_until_started(), timeout=_TIMEOUT)

    assert blocking_component.status.state is State.RUNNING
    assert blocking_component.calls == ["on_started", "on_running"]


async def test_start_clears_the_stop_event(blocking_component: _RecordingComponent):
    blocking_component.stop_event.set()

    await blocking_component.start()

    assert not blocking_component.stop_event.is_set()


@pytest.mark.parametrize("state", [State.STARTED, State.RUNNING])
async def test_start_rejects_a_live_component(
    blocking_component: _RecordingComponent,
    state: State,
):
    await blocking_component.start()
    if state is State.RUNNING:
        await asyncio.wait_for(
            blocking_component.wait_until_started(), timeout=_TIMEOUT
        )

    with pytest.raises(frmwrk_excs.ComponentAlreadyRunningError):
        await blocking_component.start()

    assert blocking_component.calls.count("on_started") == 1


async def test_start_signal_error_rolls_back_to_initialized(
    component: _RecordingComponent,
):
    component.behaviours["on_started"] = _raises(
        sig_excs.ComponentStartError(message="cannot bind", detail={"port": 80}),
    )

    with pytest.raises(frmwrk_excs.ComponentStartError) as exc_info:
        await component.start()

    # CONTRACT: signal exceptions are part of the contract and get wrapped.
    assert "cannot bind" in exc_info.value.message
    assert exc_info.value.detail == {"port": 80}
    assert exc_info.value.__cause__ is None
    assert component.status.state is State.INITIALIZED
    assert component.status.error is None
    assert component.calls == ["on_started"]


@pytest.mark.parametrize("state", _TERMINAL_STATES)
async def test_start_restarts_from_every_terminal_state(
    blocking_component: _RecordingComponent,
    state: State,
):
    # CONTRACT: start() is the restart path, no reset() required, and the transition to
    # STARTED clears any error left behind by the previous run.
    _force_state(blocking_component, state)

    await blocking_component.start()

    assert blocking_component.status.state is State.STARTED
    assert blocking_component.status.error is None

    await asyncio.wait_for(blocking_component.wait_until_started(), timeout=_TIMEOUT)

    assert blocking_component.status.state is State.RUNNING


async def test_start_reruns_every_hook_on_restart(component: _RecordingComponent):
    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)
    assert component.calls == ["on_started", "on_running", "on_completed"]

    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    assert component.calls == ["on_started", "on_running", "on_completed"] * 2


# ---------------------------------------------------------------------------
# runtime loop
# ---------------------------------------------------------------------------


async def test_runtime_loop_runs_to_completion(component: _RecordingComponent):
    # CONTRACT: a finite unit of work is a first class component shape.
    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    assert component.status.state is State.COMPLETED
    assert component.status.error is None
    assert component.calls == ["on_started", "on_running", "on_completed"]
    # CONTRACT: stop_event means "a stop was requested", so a natural completion leaves
    # it clear.
    assert not component.stop_event.is_set()


async def test_runtime_loop_signal_error_transitions_to_errored(
    component: _RecordingComponent,
):
    component.behaviours["on_running"] = _raises(
        sig_excs.ComponentRuntimeError(message="lost connection", detail={"code": 7}),
    )

    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    assert component.status.state is State.ERRORED
    assert component.calls == ["on_started", "on_running", "on_errored"]
    assert len(component.errored_with) == 1
    error = component.errored_with[0]
    assert isinstance(error, frmwrk_excs.ComponentRuntimeError)
    assert "lost connection" in error.message
    assert error.detail == {"code": 7}
    # The error handed to the hook is the same object recorded on the status.
    assert component.status.error is error
    assert component.fatal_calls == []


# ---------------------------------------------------------------------------
# Unhandled hook exceptions
# ---------------------------------------------------------------------------


# CONTRACT: an unhandled exception from any hook takes the component FATAL and calls
# on_fatal() with the original exception and the phase it escaped from. The status
# carries a ComponentFatalError whose `detail` crosses the API boundary through
# Status.to_json(), so it holds only what a client can act on: no traceback.
#
# The raising operations (start/stop/cancel) raise that same object, so the failure has
# one description rather than two, with the original exception on __cause__ for server
# side tracebacks. The runtime loop has no caller, so its failures are recorded only.
#
# REGRESSION (stop): stop() used to transition to FATAL without calling on_fatal().
@pytest.mark.parametrize(
    ("hook", "phase", "operation"),
    [
        ("on_started", ComponentLifeCyclePhase.START, "start"),
        ("on_running", ComponentLifeCyclePhase.RUNNING, None),
        ("on_completed", ComponentLifeCyclePhase.RUNNING, None),
        ("on_errored", ComponentLifeCyclePhase.ERROR, None),
        ("on_stopped", ComponentLifeCyclePhase.STOP, "stop"),
        ("on_cancelled", ComponentLifeCyclePhase.CANCEL, "cancel"),
    ],
    ids=["start", "run", "complete", "error", "stop", "cancel"],
)
async def test_an_unhandled_hook_exception_goes_fatal(
    component: _RecordingComponent,
    hook: str,
    phase: ComponentLifeCyclePhase,
    operation: str | None,
):
    boom = ValueError("boom")
    if operation in ("stop", "cancel"):
        component.behaviours["on_running"] = component.stop_event.wait
        await _bring_to_running(component)
    if hook == "on_errored":
        component.behaviours["on_running"] = _raises(
            sig_excs.ComponentRuntimeError(message="lost connection"),
        )
    component.behaviours[hook] = _raises(boom)

    if operation is None:
        await component.start()
        await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)
    else:
        with pytest.raises(frmwrk_excs.ComponentFatalError) as exc_info:
            await getattr(component, operation)()
        assert exc_info.value is component.status.error
        assert exc_info.value.__cause__ is boom

    assert component.status.state is State.FATAL
    assert isinstance(component.status.error, frmwrk_excs.ComponentFatalError)
    assert component.status.error.detail == {
        "type": "ValueError",
        "message": "boom",
        "phase": str(phase),
    }
    assert component.fatal_calls == [(boom, phase)]


# CONTRACT: on_fatal() is the last resort handler. A component that raises from it must
# not have that exception escape the runtime loop task (where nobody retrieves it) and
# must not corrupt the status. The component stays FATAL carrying the ORIGINAL error, and
# on_fatal() is never re-entered. The secondary failure is recorded on the stored error
# as `fatal_hook_error`: it cannot live on __cause__, which is reserved for the exception
# that killed the component.
async def test_runtime_loop_fatal_hook_failure_is_contained(
    component: _RecordingComponent,
):
    component.behaviours["on_running"] = _raises(ValueError("boom"))
    component.behaviours["on_fatal"] = _raises(RuntimeError("fatal handler exploded"))

    await component.start()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    assert component.status.state is State.FATAL
    assert component.status.error.detail["message"] == "boom"
    assert component.calls.count("on_fatal") == 1
    assert isinstance(component.status.error.fatal_hook_error, RuntimeError)
    assert str(component.status.error.fatal_hook_error) == "fatal handler exploded"


# The raising life cycle methods chain the original exception onto __cause__, so a failing
# on_fatal() must not cost the caller that chain: the two failures occupy separate slots.
async def test_start_fatal_hook_failure_keeps_the_original_cause(
    component: _RecordingComponent,
):
    boom = ValueError("boom")
    component.behaviours["on_started"] = _raises(boom)
    component.behaviours["on_fatal"] = _raises(RuntimeError("fatal handler exploded"))

    with pytest.raises(frmwrk_excs.ComponentFatalError) as exc_info:
        await component.start()

    assert exc_info.value.__cause__ is boom
    assert isinstance(exc_info.value.fatal_hook_error, RuntimeError)
    assert str(exc_info.value.fatal_hook_error) == "fatal handler exploded"


# ---------------------------------------------------------------------------
# stop() / cancel()
# ---------------------------------------------------------------------------


async def test_stop_transitions_through_stopping_to_stopped(
    blocking_component: _RecordingComponent,
):
    await _bring_to_running(blocking_component)
    observed: list[State] = []
    blocking_component.behaviours["on_stopped"] = lambda: observed.append(
        blocking_component.status.state,
    )

    await blocking_component.stop()
    await asyncio.wait_for(blocking_component.wait_until_stopped(), timeout=_TIMEOUT)

    assert observed == [State.STOPPING]
    assert blocking_component.status.state is State.STOPPED
    assert blocking_component.status.error is None
    assert blocking_component.stop_event.is_set()
    # A requested stop skips on_completed().
    assert blocking_component.calls == ["on_started", "on_running", "on_stopped"]


@pytest.mark.parametrize("operation", ["stop", "cancel"])
@pytest.mark.parametrize("state", _NON_RUNNING_STATES)
async def test_stop_and_cancel_reject_every_non_running_state(
    component: _RecordingComponent,
    state: State,
    operation: str,
):
    _force_state(component, state)

    with pytest.raises(frmwrk_excs.ComponentNotRunningError):
        await getattr(component, operation)()

    assert component.status.state is state
    assert component.calls == []


# REGRESSION: a refused stop used to strand the component in STOPPING, a state whose only
# outgoing edges are STOPPED and FATAL. It must roll back to RUNNING, mirroring how a
# refused start() rolls back to INITIALIZED.
async def test_stop_signal_error_rolls_back_to_running(
    blocking_component: _RecordingComponent,
):
    await _bring_to_running(blocking_component)
    blocking_component.behaviours["on_stopped"] = _raises(
        sig_excs.ComponentStopError(message="mid transaction", detail={"pending": 3}),
    )

    with pytest.raises(frmwrk_excs.ComponentStopError) as exc_info:
        await blocking_component.stop()

    assert "mid transaction" in exc_info.value.message
    assert exc_info.value.detail == {"pending": 3}
    assert blocking_component.status.state is State.RUNNING
    assert not blocking_component.stop_event.is_set()

    # The component is still live and can still be stopped afterwards.
    blocking_component.behaviours.pop("on_stopped")
    await blocking_component.stop()

    assert blocking_component.status.state is State.STOPPED


# REGRESSION (RUNNING-zombie): a refused stop must leave the component genuinely live even
# when on_stopped() suspends before raising. stop() must not release the parked
# on_running() until on_stopped() has accepted the stop. Otherwise the runtime loop drains
# on_running() while on_stopped() is suspended, and the refusal then rolls back to RUNNING
# with no runtime loop behind it, so wait_until_stopped() reports a RUNNING component at
# rest. The suspension is modelled with _settle() so the interleaving is deterministic.
async def test_refused_stop_that_suspends_keeps_the_component_live(
    blocking_component: _RecordingComponent,
):
    await _bring_to_running(blocking_component)

    async def _yield_then_refuse() -> None:
        await _settle(3)
        raise sig_excs.ComponentStopError(message="still busy")

    blocking_component.behaviours["on_stopped"] = _yield_then_refuse

    with pytest.raises(frmwrk_excs.ComponentStopError):
        await blocking_component.stop()

    assert blocking_component.status.state is State.RUNNING
    assert not blocking_component.stop_event.is_set()
    waiter = asyncio.create_task(blocking_component.wait_until_stopped())
    await _settle()
    assert not waiter.done()

    blocking_component.behaviours.pop("on_stopped")
    await blocking_component.stop()
    await asyncio.wait_for(waiter, timeout=_TIMEOUT)

    assert blocking_component.status.state is State.STOPPED


# CONTRACT: cancel() interrupts a parked on_running() (it sees CancelledError rather than
# being left to finish), lands on CANCELLED and calls on_cancelled(), and the component
# is then at rest.
async def test_cancel_interrupts_on_running_and_calls_the_hook(
    component: _RecordingComponent,
):
    interrupted: list[bool] = []

    async def _park() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            interrupted.append(True)
            raise

    component.behaviours["on_running"] = _park
    await _bring_to_running(component)

    await component.cancel()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    assert interrupted == [True]
    assert component.status.state is State.CANCELLED
    assert component.status.error is None
    assert component.calls == ["on_started", "on_running", "on_cancelled"]
    # CONTRACT: cancelling is not a stop request, so the event stays clear.
    assert not component.stop_event.is_set()


# stop_event is a signalling primitive set only by stop(); a component setting its own
# stop_event is unsupported. The framework degrades gracefully rather than corrupting
# state: the runtime loop keys its completion decision off the lifecycle state, so a
# self-set event reads as a normal completion. A later cancel() must then never raise
# anything but a framework error, and the component must be at rest.
async def test_cancel_when_the_runtime_task_has_already_finished(
    blocking_component: _RecordingComponent,
):
    await _bring_to_running(blocking_component)
    blocking_component.stop_event.set()
    await asyncio.wait_for(blocking_component.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    try:
        await blocking_component.cancel()
    except frmwrk_excs.ExtensionsFrameworkError:
        pass

    assert blocking_component.status.state in _TERMINAL_STATES


# ---------------------------------------------------------------------------
# wait_until_started() / wait_until_stopped()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", _TERMINAL_STATES)
async def test_wait_until_started_returns_on_a_terminal_state(
    component: _RecordingComponent,
    state: State,
):
    _force_state(component, state)

    await asyncio.wait_for(component.wait_until_started(), timeout=_TIMEOUT)


# REGRESSION: a start() that fails with a signal error rolls the state back to
# INITIALIZED, which wait_until_started() used to poll on, so a concurrent waiter
# busy-spun forever.
async def test_wait_until_started_returns_after_a_failed_start(
    component: _RecordingComponent,
):
    component.behaviours["on_started"] = _raises(
        sig_excs.ComponentStartError(message="cannot bind"),
    )
    waiter = asyncio.create_task(component.wait_until_started())
    await _settle()

    with pytest.raises(frmwrk_excs.ComponentStartError):
        await component.start()

    await asyncio.wait_for(waiter, timeout=_TIMEOUT)


async def test_wait_until_stopped_returns_immediately_when_never_started(
    component: _RecordingComponent,
):
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)

    assert component.status.state is State.INITIALIZED


# REGRESSION: wait_until_stopped() used to catch CancelledError indiscriminately, so a
# cancellation aimed at the CALLER was swallowed. Only the runtime task's own cancellation
# may be absorbed.
async def test_wait_until_stopped_propagates_the_callers_cancellation(
    blocking_component: _RecordingComponent,
):
    await _bring_to_running(blocking_component)
    waiter = asyncio.create_task(blocking_component.wait_until_stopped())
    await _settle()

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert waiter.cancelled()
    assert blocking_component.status.state is State.RUNNING


# ---------------------------------------------------------------------------
# reset()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", _TERMINAL_STATES)
def test_reset_returns_a_terminal_component_to_initialized(
    component: _RecordingComponent,
    state: State,
):
    _force_state(component, state)
    component.stop_event.set()

    component.reset()

    assert component.status.state is State.INITIALIZED
    assert component.status.error is None
    assert not component.stop_event.is_set()


def test_reset_is_idempotent(component: _RecordingComponent):
    component.reset()
    component.reset()

    assert component.status.state is State.INITIALIZED


# REGRESSION: reset() is only legal from INITIALIZED or a terminal state. From STARTED it
# used to succeed and orphan the live runtime loop task (which then moved the freshly
# reset status back to RUNNING); from RUNNING and STOPPING it escaped as a bare
# AssertionError. It must refuse with a framework error and leave the component live.
@pytest.mark.parametrize("state", [State.STARTED, State.RUNNING, State.STOPPING])
async def test_reset_refuses_a_live_component(
    blocking_component: _RecordingComponent,
    state: State,
):
    release_stop = asyncio.Event()
    blocking_component.behaviours["on_stopped"] = release_stop.wait
    await blocking_component.start()
    if state is not State.STARTED:
        await asyncio.wait_for(
            blocking_component.wait_until_started(), timeout=_TIMEOUT
        )
    stopper = None
    if state is State.STOPPING:
        stopper = asyncio.create_task(blocking_component.stop())
        await _settle()

    with pytest.raises(frmwrk_excs.ComponentAlreadyRunningError):
        blocking_component.reset()

    assert blocking_component.status.state is state

    # Still live: it reaches RUNNING and stops cleanly through its own runtime loop.
    release_stop.set()
    if stopper is None:
        await asyncio.wait_for(
            blocking_component.wait_until_started(), timeout=_TIMEOUT
        )
        stopper = asyncio.create_task(blocking_component.stop())
    await asyncio.wait_for(stopper, timeout=_TIMEOUT)
    await asyncio.wait_for(blocking_component.wait_until_stopped(), timeout=_TIMEOUT)
    assert blocking_component.status.state is State.STOPPED


# ---------------------------------------------------------------------------
# concurrency
# ---------------------------------------------------------------------------


# CONTRACT: lifecycle operations must be concurrency safe. The precondition guards are
# separated from their state changes by awaits, so overlapping calls must be serialized
# internally; exactly one wins and the loser gets a clean framework error.
async def test_concurrent_starts_leave_exactly_one_winner(
    blocking_component: _RecordingComponent,
):
    results = await asyncio.gather(
        blocking_component.start(),
        blocking_component.start(),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1
    assert isinstance(failures[0], frmwrk_excs.ComponentAlreadyRunningError)
    assert blocking_component.calls.count("on_started") == 1


@pytest.mark.parametrize("operations", [("stop", "cancel"), ("cancel", "stop")])
async def test_concurrent_stop_and_cancel_leave_exactly_one_winner(
    blocking_component: _RecordingComponent,
    operations: tuple[str, str],
):
    await _bring_to_running(blocking_component)
    # Force the two operations to interleave by making the stop hook yield.
    blocking_component.behaviours["on_stopped"] = lambda: asyncio.sleep(0)

    results = await asyncio.gather(
        *(getattr(blocking_component, operation)() for operation in operations),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1
    assert isinstance(failures[0], frmwrk_excs.ComponentNotRunningError)
    assert blocking_component.status.state in (State.STOPPED, State.CANCELLED)


# REGRESSION (F-lock): a component that finishes on_running() under its own steam while a
# stop() is in flight used to corrupt the status: the resuming runtime loop took the
# completion branch and attempted the illegal STOPPING -> COMPLETED edge, dragging the
# component to FATAL. Releasing on_running() from inside on_stopped() makes the
# interleaving deterministic rather than timing dependent.
async def test_stop_racing_natural_completion_does_not_corrupt_the_status(
    component: _RecordingComponent,
):
    release = asyncio.Event()
    component.behaviours["on_running"] = release.wait

    async def _release_then_yield() -> None:
        release.set()
        await _settle(3)

    component.behaviours["on_stopped"] = _release_then_yield
    await _bring_to_running(component)

    results = await asyncio.gather(component.stop(), return_exceptions=True)
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    assert not any(isinstance(result, AssertionError) for result in results)
    assert component.status.state in _TERMINAL_STATES
    assert component.status.state is not State.FATAL


# CONTRACT: a start() after a stop waits for the stopped run's on_running() to drain, and
# waits without the lifecycle lock, so the new run cannot overlap the old one. The old
# run, seeing stop_event cleared by the new start and the new run's RUNNING state, would
# otherwise take the completion branch.
async def test_start_waits_for_a_stopped_run_to_drain_without_the_lock(
    component: _RecordingComponent,
):
    drained = asyncio.Event()

    async def _drain_slowly() -> None:
        await component.stop_event.wait()
        await drained.wait()

    component.behaviours["on_running"] = _drain_slowly
    await _bring_to_running(component)
    await component.stop()

    restart = asyncio.ensure_future(component.start())
    await _settle()
    assert not restart.done()
    assert not component._lifecycle_lock.locked()
    # The old run's handle cannot be reset away while it drains.
    with pytest.raises(frmwrk_excs.ComponentAlreadyRunningError):
        component.reset()

    component.behaviours["on_running"] = component.stop_event.wait
    drained.set()
    await asyncio.wait_for(restart, timeout=_TIMEOUT)
    await asyncio.wait_for(component.wait_until_started(), timeout=_TIMEOUT)
    await _settle()

    assert component.status.state is State.RUNNING
    assert "on_completed" not in component.calls
    await component.cancel()


# CONTRACT: a start() whose wait for an undrained run is cancelled leaves the component
# as it was, with the lifecycle lock free.
async def test_a_cancelled_start_waiting_for_a_drain_changes_nothing(
    component: _RecordingComponent,
):
    never = asyncio.Event()
    component.behaviours["on_running"] = never.wait
    await _bring_to_running(component)
    await component.stop()

    restart = asyncio.ensure_future(component.start())
    await _settle()
    restart.cancel()
    with pytest.raises(asyncio.CancelledError):
        await restart

    assert component.status.state is State.STOPPED
    assert not component._lifecycle_lock.locked()
    never.set()
    await asyncio.wait_for(component.wait_until_stopped(), timeout=_TIMEOUT)


# ---------------------------------------------------------------------------
# ExtensionMetadata
#
# These call the private `_validate_metadata()` directly. Every domain base class
# (BasePlugin, BaseEventHook, the agent and listener templates) runs it from its own
# `__init_subclass__`, but the shared ExtensionMetadata core has no public trigger, and
# going through one domain would test that domain's wiring rather than the core rules.
# ---------------------------------------------------------------------------


def test_metadata_normalizes_a_fully_populated_declaration():
    class _Component(ExtensionMetadata):
        label = "my-component"
        name = "My Component"
        description = "does things"
        version = "1.2.3"
        compatible_framework_version = ">=1.0,<2.0"
        authors = {"someone"}
        extension_dependencies = {"other-component>=2.0"}

    _Component._validate_metadata()

    assert _Component.label == "my-component"
    assert _Component.name == "My Component"
    assert _Component.version == version.Version("1.2.3")
    assert _Component.compatible_framework_version == specifiers.SpecifierSet(
        ">=1.0,<2.0",
    )
    assert _Component.authors == {"someone"}
    assert _Component.extension_dependencies == {
        requirements.Requirement("other-component>=2.0")
    }
    # Seeded empty, populated later by the loader from the component's pyproject.toml.
    assert _Component.third_party_dependencies == set()


def test_metadata_defaults_name_to_label_and_empties_optional_collections():
    class _Component(ExtensionMetadata):
        label = "minimal"

    _Component._validate_metadata()

    assert _Component.name == "minimal"
    assert _Component.description == ""
    assert _Component.version is None
    assert _Component.compatible_framework_version is None
    assert _Component.authors == set()
    assert _Component.extension_dependencies == set()


def test_metadata_ignores_instance_annotations_but_checks_model_extensions():
    class _ExtendedMetadataModel(ExtensionMetadataModel):
        enabled: bool

    class _Component(ExtensionMetadata):
        _extension_metadata_model = _ExtendedMetadataModel
        label = "with-instance-state"
        enabled = True
        connection: object

    _Component._validate_metadata()
    assert _Component.enabled is True

    class _MissingExtension(ExtensionMetadata):
        _extension_metadata_model = _ExtendedMetadataModel
        label = "missing-extension"
        connection: object

    with pytest.raises(
        frmwrk_excs.MissingExtensionConfigurationParameterError,
        match="enabled",
    ):
        _MissingExtension._validate_metadata()


# Each error names what the author has to fix: the parameter, the bad value, or the module
# the declaration lives in.
@pytest.mark.parametrize(
    ("declaration", "error", "named"),
    [
        ({}, frmwrk_excs.MissingExtensionConfigurationParameterError, "label"),
        ({"label": ""}, frmwrk_excs.EmptyExtensionLabelError, __file__),
        (
            {"label": "bad-authors", "authors": 12345},
            frmwrk_excs.InvalidExtensionConfigurationParameterTypeError,
            "authors",
        ),
        (
            {"label": "bad-version", "version": "not a version"},
            frmwrk_excs.InvalidExtensionVersionError,
            "not a version",
        ),
        (
            {"label": "bad-specifier", "compatible_framework_version": "!!!"},
            frmwrk_excs.InvalidFrameworkVersionSpecifierError,
            "bad-specifier",
        ),
        (
            {"label": "bad-dependency", "extension_dependencies": {"=="}},
            frmwrk_excs.InvalidExtensionDependencyVersionSpecifierError,
            "==",
        ),
        *[
            (
                {"label": label},
                frmwrk_excs.InvalidExtensionLabelError,
                label,
            )
            for label in (
                "-leading",
                "trailing.",
                "has space",
                "has/slash",
                "caf\u00e9",
                "line\n",
            )
        ],
        *[
            (
                {"label": "bad-dependency", "extension_dependencies": {entry}},
                frmwrk_excs.InvalidExtensionDependencyVersionSpecifierError,
                entry,
            )
            for entry in (
                "other_>=1.0",
                "other[]>=1.0",
                "other[extra]>=1.0",
                'other>=1.0; python_version >= "3"',
                "other @ https://example.com/other.zip",
            )
        ],
    ],
    ids=[
        "missing-label",
        "empty-label",
        "wrong-type",
        "invalid-version",
        "invalid-framework-specifier",
        "invalid-dependency",
        "label-leading-dash",
        "label-trailing-dot",
        "label-space",
        "label-slash",
        "label-non-ascii",
        "label-trailing-newline",
        "dependency-name-not-a-label",
        "dependency-empty-extras",
        "dependency-extras",
        "dependency-marker",
        "dependency-url",
    ],
)
def test_metadata_rejects_an_invalid_declaration(
    declaration: dict,
    error: type[Exception],
    named: str,
):
    component_class = type("_Component", (ExtensionMetadata,), dict(declaration))

    with pytest.raises(error) as exc_info:
        component_class._validate_metadata()

    assert named in exc_info.value.message


@pytest.mark.parametrize(
    "label", ["a", "A1", "consortium.plugins.agent_report", "x-y_z.0"]
)
def test_metadata_accepts_a_valid_label(label: str):
    component_class = type("_Component", (ExtensionMetadata,), {"label": label})

    component_class._validate_metadata()

    assert component_class.label == label


def test_metadata_keeps_a_dependency_label_exactly_as_written():
    # Labels are matched exactly, so no PEP 503 normalization may change the name.
    class _Component(ExtensionMetadata):
        label = "dependent"
        extension_dependencies = {"Other_Component.Name>=1"}

    _Component._validate_metadata()

    assert [dependency.name for dependency in _Component.extension_dependencies] == [
        "Other_Component.Name"
    ]


# CONTRACT: _validate_metadata() is idempotent. It normalizes the class attributes in
# place into the packaging objects the framework consumes, and a subclass of an already
# validated class is validated again by __init_subclass__ against the values it
# inherited, so those normalized values have to survive a second pass.
def test_metadata_validation_survives_revalidation_and_inheritance():
    class _Component(ExtensionMetadata):
        label = "parent"
        version = "1.0.0"
        compatible_framework_version = ">=0.1.0a1"
        extension_dependencies = {"some-component==1.0.0"}

    _Component._validate_metadata()
    _Component._validate_metadata()

    class _Subcomponent(_Component):
        label = "child"

    _Subcomponent._validate_metadata()

    for validated in (_Component, _Subcomponent):
        assert validated.version == version.Version("1.0.0")
        assert validated.compatible_framework_version == specifiers.SpecifierSet(
            ">=0.1.0a1"
        )
        assert validated.extension_dependencies == {
            requirements.Requirement("some-component==1.0.0")
        }


# ---------------------------------------------------------------------------
# Life cycle exception set
# ---------------------------------------------------------------------------


# A domain that overrides the life cycle exception set, standing in for BaseListener and
# friends. The message templates render "$C_LOWER$" as "widget", so a message that was
# formatted twice is visible as a repeated prefix.
class _WidgetsFrameworkError(frmwrk_excs.ExtensionsFrameworkError):
    code = "WIDGETS_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "widget"


class _WidgetStartError(frmwrk_excs.ComponentStartError, _WidgetsFrameworkError):
    code = "WIDGET_START_ERROR"


class _WidgetStopError(frmwrk_excs.ComponentStopError, _WidgetsFrameworkError):
    code = "WIDGET_STOP_ERROR"


class _WidgetRuntimeError(frmwrk_excs.ComponentRuntimeError, _WidgetsFrameworkError):
    code = "WIDGET_RUNTIME_ERROR"


class _WidgetFatalError(frmwrk_excs.ComponentFatalError, _WidgetsFrameworkError):
    code = "WIDGET_FATAL_ERROR"


class _WidgetNotRunningError(
    frmwrk_excs.ComponentNotRunningError,
    _WidgetsFrameworkError,
):
    code = "WIDGET_NOT_RUNNING_ERROR"


class _WidgetAlreadyRunningError(
    frmwrk_excs.ComponentAlreadyRunningError,
    _WidgetsFrameworkError,
):
    code = "WIDGET_ALREADY_RUNNING_ERROR"


class _WidgetComponent(_RecordingComponent):
    _component_life_cycle_exceptions = ComponentLifeCycleExceptions(
        start=_WidgetStartError,
        stop=_WidgetStopError,
        runtime=_WidgetRuntimeError,
        fatal=_WidgetFatalError,
        not_running=_WidgetNotRunningError,
        already_running=_WidgetAlreadyRunningError,
    )

    def __str__(self) -> str:
        return "test-widget"


@pytest.fixture
def widget_component() -> _WidgetComponent:
    widget = _WidgetComponent()
    widget.behaviours["on_running"] = widget.stop_event.wait
    return widget


# REGRESSION: the domain error used to be produced by the domain base class catching the
# generic component error and re-raising, which fed an already formatted message back
# through a second template and nested the prefix ("Failed to start the widget X. Failed
# to start the component X. ..."). The life cycle now raises the domain class directly, so
# the prefix is applied exactly once.
#
# A signal error is part of the contract, so the domain error replaces it outright: the
# raising operations raise `from None` even when the signal error carries its own cause.
@pytest.mark.parametrize(
    ("hook", "signal_error", "domain_error"),
    [
        ("on_started", sig_excs.ComponentStartError, _WidgetStartError),
        ("on_stopped", sig_excs.ComponentStopError, _WidgetStopError),
        ("on_running", sig_excs.ComponentRuntimeError, _WidgetRuntimeError),
    ],
    ids=["start", "stop", "run"],
)
async def test_a_signal_error_becomes_the_domain_error_formatted_once(
    widget_component: _WidgetComponent,
    hook: str,
    signal_error: type[Exception],
    domain_error: type[Exception],
):
    raised = signal_error(message="raw signal message.")
    raised.__cause__ = OSError("address already in use")
    widget_component.behaviours[hook] = _raises(raised)

    if hook == "on_started":
        with pytest.raises(domain_error) as exc_info:
            await widget_component.start()
        error = exc_info.value
    elif hook == "on_stopped":
        await _bring_to_running(widget_component)
        with pytest.raises(domain_error) as exc_info:
            await widget_component.stop()
        error = exc_info.value
    else:
        await widget_component.start()
        await asyncio.wait_for(widget_component.wait_until_stopped(), timeout=_TIMEOUT)
        error = widget_component.status.error
        assert isinstance(error, domain_error)

    assert error.__cause__ is None
    assert error.message.count("Failed to") == 1
    assert "the widget test-widget" in error.message
    assert error.message.endswith("raw signal message.")


async def test_fatal_error_is_raised_as_the_domain_error(
    widget_component: _WidgetComponent,
):
    boom = ValueError("boom")
    widget_component.behaviours["on_started"] = _raises(boom)

    with pytest.raises(_WidgetFatalError) as exc_info:
        await widget_component.start()

    assert exc_info.value.__cause__ is boom
    assert exc_info.value.message.count("Failed to") == 1
    assert "the widget test-widget" in exc_info.value.message
    assert widget_component.status.error is exc_info.value


# The state guards carry no `error_message`, so they cannot nest, but they must still be
# raised as the domain class rather than the generic component class.
async def test_state_guards_raise_the_domain_error(
    widget_component: _WidgetComponent,
):
    with pytest.raises(_WidgetNotRunningError):
        await widget_component.stop()

    with pytest.raises(_WidgetNotRunningError):
        await widget_component.cancel()

    await _bring_to_running(widget_component)

    with pytest.raises(_WidgetAlreadyRunningError):
        await widget_component.start()


# A domain that overrides only some slots keeps the generic error for the rest. This is
# the shape BaseAgentGeneratorBuildStep uses: a build step specific runtime error, generic
# component errors everywhere else.
async def test_partial_exception_set_falls_back_to_the_generic_errors():
    class _PartialComponent(_RecordingComponent):
        _component_life_cycle_exceptions = ComponentLifeCycleExceptions(
            runtime=_WidgetRuntimeError,
        )

    instance = _PartialComponent()
    instance.behaviours["on_started"] = _raises(
        sig_excs.ComponentStartError(message="raw signal message."),
    )

    with pytest.raises(frmwrk_excs.ComponentStartError) as exc_info:
        await instance.start()

    assert not isinstance(exc_info.value, _WidgetsFrameworkError)
    assert "the component test-component" in exc_info.value.message

    # The failed signal start rolled back to INITIALIZED, so the component can be started
    # again directly.
    instance.behaviours["on_started"] = _raises(ValueError("boom"))

    with pytest.raises(frmwrk_excs.ComponentFatalError) as fatal_exc_info:
        await instance.start()

    assert not isinstance(fatal_exc_info.value, _WidgetsFrameworkError)
