import asyncio
import contextlib
import inspect
from collections.abc import Callable
from unittest.mock import AsyncMock

import pytest
from packaging import requirements, specifiers, version

from consortium.framework._core.extensions import (
    ExtensionMetadata,
    ExtensionMetadataModel,
)
from consortium.framework._core.runnables import (
    RunnableLifeCycle,
    RunnableLifeCycleExceptions,
    RunnableLifeCyclePhase,
    State,
)
from consortium.framework._core.runnables.runnable_status import Status
from consortium.framework.framework_exceptions import (
    extensions_framework_exceptions as frmwrk_excs,
)
from consortium.framework.signal_exceptions import (
    _runnable_signal_exceptions as sig_excs,
)

pytestmark = pytest.mark.anyio

# Upper bound for any await that is expected to complete promptly. Kept small so that a
# contract violation surfaces as a fast failure instead of a hung test session.
_TIMEOUT = 0.5

# Every state that is not RUNNING, used to prove the `stop()`/`cancel()` guards.
_NON_RUNNING_STATES = [state for state in State if state is not State.RUNNING]

# States a runnable can come to rest in once its runtime loop has finished.
_TERMINAL_STATES = [
    State.COMPLETED,
    State.STOPPED,
    State.CANCELLED,
    State.ERRORED,
    State.FATAL,
]


def _fatal_error(
    underlying_exception: Exception | None = None,
) -> frmwrk_excs.RunnableFatalError:
    return frmwrk_excs.RunnableFatalError(
        runnable_str="test-runnable",
        operation="start",
        phase=str(RunnableLifeCyclePhase.START),
        underlying_exception=underlying_exception or ValueError("fatal error"),
    )


# The error type a status carries in each of its two error states. FATAL carries a
# RunnableFatalError and ERRORED a RunnableRuntimeError, so a helper that stands in for
# "whatever error this state requires" has to pick by state.
def _error_for_state(state: State) -> frmwrk_excs.RunnableOperationError | None:
    if state is State.FATAL:
        return _fatal_error()
    if state is State.ERRORED:
        return frmwrk_excs.RunnableRuntimeError(
            runnable_str="test-runnable",
            error_message="runtime error",
            detail={},
        )
    return None


# Build a zero argument callable that raises `exc`, for use as a hook behaviour.
def _raises(exc: BaseException) -> Callable[[], None]:
    def _behaviour() -> None:
        raise exc

    return _behaviour


async def _hang() -> None:
    await asyncio.Event().wait()


# Yield control to the event loop enough times for a pending runtime loop task to make
# progress. Used where the contract deliberately does not synchronise.
async def _settle(iterations: int = 10) -> None:
    for _ in range(iterations):
        await asyncio.sleep(0)


# A concrete life cycle whose every hook records that it ran and then executes an
# optional per test behaviour. Behaviours are plain callables; if one returns an
# awaitable it is awaited, so `runnable.stop_event.wait` can be installed directly to
# model a long running runnable.
class _RecordingRunnable(RunnableLifeCycle):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[str] = []
        self.behaviours: dict[str, Callable[[], object]] = {}
        self.errored_with: list[frmwrk_excs.RunnableRuntimeError] = []
        self.fatal_calls: list[tuple[BaseException, RunnableLifeCyclePhase]] = []

    def __str__(self) -> str:
        return "test-runnable"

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

    async def on_errored(self, error: frmwrk_excs.RunnableRuntimeError) -> None:
        self.errored_with.append(error)
        await self._dispatch("on_errored")

    async def on_fatal(
        self,
        exc: Exception,
        phase: RunnableLifeCyclePhase,
    ) -> None:
        self.fatal_calls.append((exc, phase))
        await self._dispatch("on_fatal")


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture
def runnable() -> _RecordingRunnable:
    return _RecordingRunnable()


# A runnable whose `on_running()` blocks until a stop is requested, i.e. the long
# running shape of a runnable rather than the finite unit of work shape.
@pytest.fixture
def blocking_runnable() -> _RecordingRunnable:
    instance = _RecordingRunnable()
    instance.behaviours["on_running"] = instance.stop_event.wait
    return instance


async def _bring_to_running(instance: _RecordingRunnable) -> None:
    await instance.start()
    await asyncio.wait_for(instance.wait_until_started(), timeout=_TIMEOUT)
    assert instance.status.state is State.RUNNING


# Force a status onto a runnable without going through the life cycle. Used only by the
# precondition guard tests, which must be independent of whether the paths that normally
# produce those states are themselves working.
def _force_state(instance: _RecordingRunnable, state: State) -> None:
    instance.status.state = state
    instance.status.error = _error_for_state(state)


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


# REGRESSION (fatal case): to_json() used to gate serialization on RunnableRuntimeError
# alone. A RunnableFatalError is a sibling of that class, not a subclass, so a FATAL
# runnable serialized as an error-less failure and clients were never told why it died.
@pytest.mark.parametrize(
    ("on_running", "expected_state"),
    [
        (None, State.COMPLETED),
        (
            sig_excs.RunnableRuntimeError(message="lost", detail={"code": 7}),
            State.ERRORED,
        ),
        (ValueError("boom"), State.FATAL),
    ],
    ids=["no-error", "runtime-error", "fatal-error"],
)
async def test_status_to_json_serializes_the_error_a_runnable_ended_with(
    runnable: _RecordingRunnable,
    on_running: Exception | None,
    expected_state: State,
):
    if on_running is not None:
        runnable.behaviours["on_running"] = _raises(on_running)

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    error = runnable.status.error
    assert runnable.status.state is expected_state
    assert runnable.status.to_json() == {
        "state": str(expected_state),
        "error": None
        if error is None
        else {"code": error.code, "message": error.message, "detail": error.detail},
    }


async def test_changing_a_serialized_status_does_not_change_the_status(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_running"] = _raises(
        sig_excs.RunnableRuntimeError(message="lost", detail={"hosts": ["a"]})
    )
    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    runnable.status.to_json()["error"]["detail"]["hosts"].append("b")

    assert runnable.status.to_json()["error"]["detail"] == {"hosts": ["a"]}


def test_status_to_json_ignores_a_foreign_error_object():
    status = Status()
    status.error = ValueError("not a runnable runtime error")

    assert status.to_json()["error"] is None


# An exception carrying no message renders as its bare type. Formatting it the usual way
# would leave a dangling "ValueError: " that reads as truncated output.
def test_fatal_error_omits_the_colon_for_an_empty_underlying_message():
    error = _fatal_error(underlying_exception=ValueError())

    assert error.message.endswith("ValueError")
    assert error.detail == {
        "type": "ValueError",
        "message": "",
        "phase": str(RunnableLifeCyclePhase.START),
    }


# ---------------------------------------------------------------------------
# start()
# ---------------------------------------------------------------------------


async def test_start_transitions_to_started_then_running(
    blocking_runnable: _RecordingRunnable,
):
    await blocking_runnable.start()

    # CONTRACT: start() is deliberately not synchronising. The runtime loop task has not
    # taken its first step yet, so the runnable is STARTED and not yet RUNNING.
    assert blocking_runnable.status.state is State.STARTED
    assert blocking_runnable.calls == ["on_started"]

    await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)

    assert blocking_runnable.status.state is State.RUNNING
    assert blocking_runnable.calls == ["on_started", "on_running"]


async def test_start_clears_the_stop_event(blocking_runnable: _RecordingRunnable):
    blocking_runnable.stop_event.set()

    await blocking_runnable.start()

    assert not blocking_runnable.stop_event.is_set()


@pytest.mark.parametrize("state", [State.STARTED, State.RUNNING])
async def test_start_rejects_a_live_runnable(
    blocking_runnable: _RecordingRunnable,
    state: State,
):
    await blocking_runnable.start()
    if state is State.RUNNING:
        await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)

    with pytest.raises(frmwrk_excs.RunnableAlreadyRunningError):
        await blocking_runnable.start()

    assert blocking_runnable.calls.count("on_started") == 1


async def test_start_signal_error_rolls_back_to_initialized(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_started"] = _raises(
        sig_excs.RunnableStartError(message="cannot bind", detail={"port": 80}),
    )

    with pytest.raises(frmwrk_excs.RunnableStartError) as exc_info:
        await runnable.start()

    # CONTRACT: signal exceptions are part of the contract and get wrapped.
    assert "cannot bind" in exc_info.value.message
    assert exc_info.value.detail == {"port": 80}
    assert exc_info.value.__cause__ is None
    assert runnable.status.state is State.INITIALIZED
    assert runnable.status.error is None
    assert runnable.calls == ["on_started"]


@pytest.mark.parametrize("state", _TERMINAL_STATES)
async def test_start_restarts_from_every_terminal_state(
    blocking_runnable: _RecordingRunnable,
    state: State,
):
    # CONTRACT: start() is the restart path, no reset() required, and the transition to
    # STARTED clears any error left behind by the previous run.
    _force_state(blocking_runnable, state)

    await blocking_runnable.start()

    assert blocking_runnable.status.state is State.STARTED
    assert blocking_runnable.status.error is None

    await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)

    assert blocking_runnable.status.state is State.RUNNING


async def test_start_reruns_every_hook_on_restart(runnable: _RecordingRunnable):
    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    assert runnable.calls == ["on_started", "on_running", "on_completed"]

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.calls == ["on_started", "on_running", "on_completed"] * 2


# ---------------------------------------------------------------------------
# runtime loop
# ---------------------------------------------------------------------------


async def test_runtime_loop_runs_to_completion(runnable: _RecordingRunnable):
    # CONTRACT: a finite unit of work is a first class runnable shape.
    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is State.COMPLETED
    assert runnable.status.error is None
    assert runnable.calls == ["on_started", "on_running", "on_completed"]
    # CONTRACT: stop_event means "a stop was requested", so a natural completion leaves
    # it clear.
    assert not runnable.stop_event.is_set()


async def test_runtime_loop_signal_error_transitions_to_errored(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_running"] = _raises(
        sig_excs.RunnableRuntimeError(message="lost connection", detail={"code": 7}),
    )

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is State.ERRORED
    assert runnable.calls == ["on_started", "on_running", "on_errored"]
    assert len(runnable.errored_with) == 1
    error = runnable.errored_with[0]
    assert isinstance(error, frmwrk_excs.RunnableRuntimeError)
    assert "lost connection" in error.message
    assert error.detail == {"code": 7}
    # The error handed to the hook is the same object recorded on the status.
    assert runnable.status.error is error
    assert runnable.fatal_calls == []


# ---------------------------------------------------------------------------
# Unhandled hook exceptions
# ---------------------------------------------------------------------------


# CONTRACT: an unhandled exception from any hook takes the runnable FATAL and calls
# on_fatal() with the original exception and the phase it escaped from. The status
# carries a RunnableFatalError whose `detail` crosses the API boundary through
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
        ("on_started", RunnableLifeCyclePhase.START, "start"),
        ("on_running", RunnableLifeCyclePhase.RUNNING, None),
        ("on_completed", RunnableLifeCyclePhase.RUNNING, None),
        ("on_errored", RunnableLifeCyclePhase.ERROR, None),
        ("on_stopped", RunnableLifeCyclePhase.STOP, "stop"),
        ("on_cancelled", RunnableLifeCyclePhase.CANCEL, "cancel"),
    ],
    ids=["start", "run", "complete", "error", "stop", "cancel"],
)
async def test_an_unhandled_hook_exception_goes_fatal(
    runnable: _RecordingRunnable,
    hook: str,
    phase: RunnableLifeCyclePhase,
    operation: str | None,
):
    boom = ValueError("boom")
    if operation in ("stop", "cancel"):
        runnable.behaviours["on_running"] = runnable.stop_event.wait
        await _bring_to_running(runnable)
    if hook == "on_errored":
        runnable.behaviours["on_running"] = _raises(
            sig_excs.RunnableRuntimeError(message="lost connection"),
        )
    runnable.behaviours[hook] = _raises(boom)

    if operation is None:
        await runnable.start()
        await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    else:
        with pytest.raises(frmwrk_excs.RunnableFatalError) as exc_info:
            await getattr(runnable, operation)()
        assert exc_info.value is runnable.status.error
        assert exc_info.value.__cause__ is boom

    assert runnable.status.state is State.FATAL
    assert isinstance(runnable.status.error, frmwrk_excs.RunnableFatalError)
    assert runnable.status.error.detail == {
        "type": "ValueError",
        "message": "boom",
        "phase": str(phase),
    }
    assert runnable.fatal_calls == [(boom, phase)]


# CONTRACT: on_fatal() is the last resort handler. A runnable that raises from it must
# not have that exception escape the runtime loop task (where nobody retrieves it) and
# must not corrupt the status. The runnable stays FATAL carrying the ORIGINAL error, and
# on_fatal() is never re-entered. The secondary failure is recorded on the stored error
# as `fatal_hook_error`: it cannot live on __cause__, which is reserved for the exception
# that killed the runnable.
async def test_runtime_loop_fatal_hook_failure_is_contained(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_running"] = _raises(ValueError("boom"))
    runnable.behaviours["on_fatal"] = _raises(RuntimeError("fatal handler exploded"))

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    assert runnable.status.state is State.FATAL
    assert runnable.status.error.detail["message"] == "boom"
    assert runnable.calls.count("on_fatal") == 1
    assert isinstance(runnable.status.error.fatal_hook_error, RuntimeError)
    assert str(runnable.status.error.fatal_hook_error) == "fatal handler exploded"


# The raising life cycle methods chain the original exception onto __cause__, so a failing
# on_fatal() must not cost the caller that chain: the two failures occupy separate slots.
async def test_start_fatal_hook_failure_keeps_the_original_cause(
    runnable: _RecordingRunnable,
):
    boom = ValueError("boom")
    runnable.behaviours["on_started"] = _raises(boom)
    runnable.behaviours["on_fatal"] = _raises(RuntimeError("fatal handler exploded"))

    with pytest.raises(frmwrk_excs.RunnableFatalError) as exc_info:
        await runnable.start()

    assert exc_info.value.__cause__ is boom
    assert isinstance(exc_info.value.fatal_hook_error, RuntimeError)
    assert str(exc_info.value.fatal_hook_error) == "fatal handler exploded"


# ---------------------------------------------------------------------------
# stop() / cancel()
# ---------------------------------------------------------------------------


async def test_stop_transitions_through_stopping_to_stopped(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    observed: list[State] = []
    blocking_runnable.behaviours["on_stopped"] = lambda: observed.append(
        blocking_runnable.status.state,
    )

    await blocking_runnable.stop()
    await asyncio.wait_for(blocking_runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert observed == [State.STOPPING]
    assert blocking_runnable.status.state is State.STOPPED
    assert blocking_runnable.status.error is None
    assert blocking_runnable.stop_event.is_set()
    # A requested stop skips on_completed().
    assert blocking_runnable.calls == ["on_started", "on_running", "on_stopped"]


@pytest.mark.parametrize("operation", ["stop", "cancel"])
@pytest.mark.parametrize("state", _NON_RUNNING_STATES)
async def test_stop_and_cancel_reject_every_non_running_state(
    runnable: _RecordingRunnable,
    state: State,
    operation: str,
):
    _force_state(runnable, state)

    with pytest.raises(frmwrk_excs.RunnableNotRunningError):
        await getattr(runnable, operation)()

    assert runnable.status.state is state
    assert runnable.calls == []


# REGRESSION: a refused stop used to strand the runnable in STOPPING, a state whose only
# outgoing edges are STOPPED and FATAL. It must roll back to RUNNING, mirroring how a
# refused start() rolls back to INITIALIZED.
async def test_stop_signal_error_rolls_back_to_running(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    blocking_runnable.behaviours["on_stopped"] = _raises(
        sig_excs.RunnableStopError(message="mid transaction", detail={"pending": 3}),
    )

    with pytest.raises(frmwrk_excs.RunnableStopError) as exc_info:
        await blocking_runnable.stop()

    assert "mid transaction" in exc_info.value.message
    assert exc_info.value.detail == {"pending": 3}
    assert blocking_runnable.status.state is State.RUNNING
    assert not blocking_runnable.stop_event.is_set()

    # The runnable is still live and can still be stopped afterwards.
    blocking_runnable.behaviours.pop("on_stopped")
    await blocking_runnable.stop()

    assert blocking_runnable.status.state is State.STOPPED


# REGRESSION (RUNNING-zombie): a refused stop must leave the runnable genuinely live even
# when on_stopped() suspends before raising. stop() must not release the parked
# on_running() until on_stopped() has accepted the stop. Otherwise the runtime loop drains
# on_running() while on_stopped() is suspended, and the refusal then rolls back to RUNNING
# with no runtime loop behind it, so wait_until_stopped() reports a RUNNING runnable at
# rest. The suspension is modelled with _settle() so the interleaving is deterministic.
async def test_refused_stop_that_suspends_keeps_the_runnable_live(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)

    async def _yield_then_refuse() -> None:
        await _settle(3)
        raise sig_excs.RunnableStopError(message="still busy")

    blocking_runnable.behaviours["on_stopped"] = _yield_then_refuse

    with pytest.raises(frmwrk_excs.RunnableStopError):
        await blocking_runnable.stop()

    assert blocking_runnable.status.state is State.RUNNING
    assert not blocking_runnable.stop_event.is_set()
    waiter = asyncio.create_task(blocking_runnable.wait_until_stopped())
    await _settle()
    assert not waiter.done()

    blocking_runnable.behaviours.pop("on_stopped")
    await blocking_runnable.stop()
    await asyncio.wait_for(waiter, timeout=_TIMEOUT)

    assert blocking_runnable.status.state is State.STOPPED


# CONTRACT: cancel() interrupts a parked on_running() (it sees CancelledError rather than
# being left to finish), lands on CANCELLED and calls on_cancelled(), and the runnable
# is then at rest.
async def test_cancel_interrupts_on_running_and_calls_the_hook(
    runnable: _RecordingRunnable,
):
    interrupted: list[bool] = []

    async def _park() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            interrupted.append(True)
            raise

    runnable.behaviours["on_running"] = _park
    await _bring_to_running(runnable)

    await runnable.cancel()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert interrupted == [True]
    assert runnable.status.state is State.CANCELLED
    assert runnable.status.error is None
    assert runnable.calls == ["on_started", "on_running", "on_cancelled"]
    # CONTRACT: cancelling is not a stop request, so the event stays clear.
    assert not runnable.stop_event.is_set()


# stop_event is a signalling primitive set only by stop(); a runnable setting its own
# stop_event is unsupported. The framework degrades gracefully rather than corrupting
# state: the runtime loop keys its completion decision off the lifecycle state, so a
# self-set event reads as a normal completion. A later cancel() must then never raise
# anything but a framework error, and the runnable must be at rest.
async def test_cancel_when_the_runtime_task_has_already_finished(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    blocking_runnable.stop_event.set()
    await asyncio.wait_for(blocking_runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    try:
        await blocking_runnable.cancel()
    except frmwrk_excs.ExtensionsFrameworkError:
        pass

    assert blocking_runnable.status.state in _TERMINAL_STATES


# ---------------------------------------------------------------------------
# wait_until_started() / wait_until_stopped()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", _TERMINAL_STATES)
async def test_wait_until_started_returns_on_a_terminal_state(
    runnable: _RecordingRunnable,
    state: State,
):
    _force_state(runnable, state)

    await asyncio.wait_for(runnable.wait_until_started(), timeout=_TIMEOUT)


# REGRESSION: a start() that fails with a signal error rolls the state back to
# INITIALIZED, which wait_until_started() used to poll on, so a concurrent waiter
# busy-spun forever.
async def test_wait_until_started_returns_after_a_failed_start(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_started"] = _raises(
        sig_excs.RunnableStartError(message="cannot bind"),
    )
    waiter = asyncio.create_task(runnable.wait_until_started())
    await _settle()

    with pytest.raises(frmwrk_excs.RunnableStartError):
        await runnable.start()

    await asyncio.wait_for(waiter, timeout=_TIMEOUT)


# REGRESSION: a start() cancelled while on_started() awaits (by its caller, or by a
# timeout) left the runnable STARTED with the start never concluded, so a waiter in
# wait_until_started() waited forever for a start that had ended.
async def test_a_cancelled_start_settles_like_a_refused_one(
    blocking_runnable: _RecordingRunnable,
):
    release = asyncio.Event()
    blocking_runnable.behaviours["on_started"] = release.wait
    start = asyncio.create_task(blocking_runnable.start())
    await _settle()
    assert blocking_runnable.status.state is State.STARTED
    waiter = asyncio.create_task(blocking_runnable.wait_until_started())
    await _settle()
    assert not waiter.done()

    start.cancel()
    with pytest.raises(asyncio.CancelledError):
        await start

    await asyncio.wait_for(waiter, timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.INITIALIZED
    assert blocking_runnable.status.error is None
    # The lifecycle lock is free again, and the runnable can be started afterwards.
    blocking_runnable.behaviours.pop("on_started")
    await blocking_runnable.start()
    await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.RUNNING


# REGRESSION: a stop cancelled while on_stopped() ran (an unload's timeout cancels it)
# used to leave the runnable in STOPPING with on_running() still parked: no later stop()
# or cancel() would take it, so its loop ran on through its teardown. The stop is not
# committed, so it settles back on RUNNING, as a refused stop does.
async def test_a_cancelled_stop_settles_back_to_running(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    release = asyncio.Event()
    blocking_runnable.behaviours["on_stopped"] = release.wait
    stop = asyncio.create_task(blocking_runnable.stop())
    await _settle()
    assert blocking_runnable.status.state is State.STOPPING

    stop.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stop

    assert blocking_runnable.status.state is State.RUNNING
    assert not blocking_runnable.stop_event.is_set()
    waiter = asyncio.create_task(blocking_runnable.wait_until_stopped())
    await _settle()
    assert not waiter.done()

    blocking_runnable.behaviours.pop("on_stopped")
    await asyncio.wait_for(blocking_runnable.stop(), timeout=_TIMEOUT)
    await asyncio.wait_for(waiter, timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.STOPPED


async def test_a_stop_timed_out_in_on_stopped_can_be_cancelled_after(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    blocking_runnable.behaviours["on_stopped"] = asyncio.Event().wait

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(blocking_runnable.stop(), timeout=0.05)

    assert blocking_runnable.status.state is State.RUNNING
    await asyncio.wait_for(blocking_runnable.cancel(), timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.CANCELLED
    assert "on_cancelled" in blocking_runnable.calls
    await asyncio.wait_for(blocking_runnable.wait_until_stopped(), timeout=_TIMEOUT)


# A stop that is not committed rolls back to RUNNING only if the run is still going.
# The run can end while on_stopped() decides: on_running() raising takes it FATAL, which
# is left as it is (rolling back from it used to raise AssertionError instead of the
# stop's own outcome); on_running() returning ends it, so it settles on STOPPED rather
# than on a RUNNING nothing runs.
@pytest.mark.parametrize("outcome", ["refused", "cancelled"])
@pytest.mark.parametrize(
    ("run_ends_with", "expected_state"),
    [(ValueError("run failed"), State.FATAL), (None, State.STOPPED)],
    ids=["run-goes-fatal", "run-completes"],
)
async def test_an_uncommitted_stop_respects_a_run_that_ended_meanwhile(
    runnable: _RecordingRunnable, outcome, run_ends_with, expected_state
):
    end_run = asyncio.Event()
    decide = asyncio.Event()

    async def _run() -> None:
        await end_run.wait()
        if run_ends_with is not None:
            raise run_ends_with

    async def _on_stopped() -> None:
        await decide.wait()
        if outcome == "refused":
            raise sig_excs.RunnableStopError(message="no")

    runnable.behaviours["on_running"] = _run
    runnable.behaviours["on_stopped"] = _on_stopped
    await _bring_to_running(runnable)
    stop = asyncio.create_task(runnable.stop())
    await _settle()
    assert runnable.status.state is State.STOPPING

    end_run.set()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    if outcome == "refused":
        decide.set()
        with pytest.raises(frmwrk_excs.RunnableStopError):
            await asyncio.wait_for(stop, timeout=_TIMEOUT)
    else:
        stop.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stop
    assert runnable.status.state is expected_state


# A cancel() that is itself cancelled (a timeout around it) returns at once, even from a
# run that ignores its cancellation, and does not run on_cancelled. The run, cancelled
# all the same, settles on CANCELLED when it ends.
async def test_a_cancel_that_times_out_does_not_wait_for_a_stubborn_run(
    runnable: _RecordingRunnable,
):
    release = asyncio.Event()

    async def _stubborn() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    runnable.behaviours["on_running"] = _stubborn
    await _bring_to_running(runnable)
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(runnable.cancel(), timeout=0.05)
        assert runnable.status.state is State.RUNNING
    finally:
        release.set()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()
    assert runnable.status.state is State.CANCELLED
    assert "on_cancelled" not in runnable.calls


# A run that goes on after its stop was committed (it ignores stop_event) is cancelled
# by _cancel_run_still_draining, which leaves the state as it is.
async def test_a_run_still_draining_after_its_stop_can_be_cancelled(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_running"] = asyncio.Event().wait
    await _bring_to_running(runnable)
    await asyncio.wait_for(runnable.stop(), timeout=_TIMEOUT)
    assert runnable.status.state is State.STOPPED
    waiter = asyncio.create_task(runnable.wait_until_stopped())
    await _settle()
    assert not waiter.done()

    assert await asyncio.wait_for(runnable._cancel_run_still_draining(), _TIMEOUT)
    await asyncio.wait_for(waiter, timeout=_TIMEOUT)
    assert runnable.status.state is State.STOPPED
    # Nothing left to cancel, and a RUNNING runnable is cancel()'s, not this.
    assert not await runnable._cancel_run_still_draining()


# A run that has ended its work but not returned would hold up the next start forever, so
# cancel() ends it in every state it can be in, and leaves that state as it is.
@pytest.mark.parametrize(
    ("behaviours", "stopped", "state"),
    [
        ({"on_running": _hang}, True, State.STOPPED),
        (
            {"on_running": _hang, "on_stopped": _raises(OSError("closed"))},
            True,
            State.FATAL,
        ),
        ({"on_completed": _hang}, False, State.COMPLETED),
        (
            {
                "on_running": _raises(sig_excs.RunnableRuntimeError(message="failed")),
                "on_errored": _hang,
            },
            False,
            State.ERRORED,
        ),
        (
            {"on_running": _raises(OSError("closed")), "on_fatal": _hang},
            False,
            State.FATAL,
        ),
    ],
)
async def test_a_run_that_goes_on_after_its_end_can_be_cancelled(
    runnable: _RecordingRunnable, behaviours, stopped, state
):
    runnable.behaviours.update(behaviours)
    await runnable.start()
    await _settle()
    if stopped:
        with contextlib.suppress(frmwrk_excs.RunnableFatalError):
            await runnable.stop()
    assert runnable.status.state is state
    with pytest.raises(frmwrk_excs.RunnableAlreadyRunningError):
        runnable.reset()

    await asyncio.wait_for(runnable.cancel(), timeout=_TIMEOUT)

    assert runnable.status.state is state
    runnable.behaviours.clear()
    await asyncio.wait_for(runnable.start(), timeout=_TIMEOUT)


# A hook at the end of a run cannot cancel that run, which would wait for itself.
async def test_a_run_cannot_be_cancelled_from_its_own_last_hook(
    runnable: _RecordingRunnable,
):
    refused = []

    async def _cancel_itself() -> None:
        try:
            await runnable.cancel()
        except frmwrk_excs.RunnableNotRunningError as exc:
            refused.append(exc)

    runnable.behaviours["on_completed"] = _cancel_itself
    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    assert refused
    assert runnable.status.state is State.COMPLETED


# What the stopped run still has going, such as a build step, is wound down even if the
# time limit of the stop ends it in on_fatal().
async def test_a_stop_that_times_out_in_on_fatal_is_wound_down(
    blocking_runnable: _RecordingRunnable, monkeypatch
):
    wind_down = AsyncMock()
    monkeypatch.setattr(blocking_runnable, "_on_stop_committed", wind_down)
    await _bring_to_running(blocking_runnable)
    blocking_runnable.behaviours["on_stopped"] = _raises(OSError("closed"))
    blocking_runnable.behaviours["on_fatal"] = _hang
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(blocking_runnable.stop(), timeout=0.05)
    wind_down.assert_awaited_once()


# A cancel() called from a task that is itself being cancelled (from its `except
# CancelledError` block, as an agent generator cancels its build step) is not mistaken
# for a cancel() that was cancelled: it waits for the run and runs on_cancelled.
async def test_a_cancel_from_a_cancelled_task_still_runs_on_cancelled(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    entered = asyncio.Event()

    async def _owner() -> None:
        try:
            entered.set()
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await blocking_runnable.cancel()
            raise

    owner = asyncio.create_task(_owner())
    await entered.wait()
    owner.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(owner, timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.CANCELLED
    assert "on_cancelled" in blocking_runnable.calls


# A second cancel() after one that gave up runs on_cancelled: the run is its to settle.
async def test_a_cancel_after_one_that_timed_out_runs_on_cancelled(
    runnable: _RecordingRunnable,
):
    release = asyncio.Event()

    async def _slow_to_wind_down() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    runnable.behaviours["on_running"] = _slow_to_wind_down
    await _bring_to_running(runnable)
    try:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(runnable.cancel(), timeout=0.05)
        second = asyncio.create_task(runnable.cancel())
        await _settle()
        release.set()
        await asyncio.wait_for(second, timeout=_TIMEOUT)
    finally:
        release.set()
    assert runnable.status.state is State.CANCELLED
    assert "on_cancelled" in runnable.calls


# _cancel_run_still_draining leaves alone a run that is not let go of: one whose stop
# is still undecided (STOPPING) is live, and not its to cancel.
async def test_a_run_whose_stop_is_undecided_is_not_cancelled_as_draining(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    decide = asyncio.Event()
    blocking_runnable.behaviours["on_stopped"] = decide.wait
    stop = asyncio.create_task(blocking_runnable.stop())
    try:
        await _settle()
        assert blocking_runnable.status.state is State.STOPPING
        assert not await blocking_runnable._cancel_run_still_draining()
        assert not blocking_runnable._runtime_loop_task.done()
    finally:
        decide.set()
    await asyncio.wait_for(stop, timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.STOPPED


# A cancel() whose caller already has a cancellation pending gives up on the run at
# once; the run still settles on CANCELLED when it ends, rather than staying RUNNING.
async def test_a_cancel_from_a_caller_with_a_pending_cancellation_settles_the_run(
    runnable: _RecordingRunnable,
):
    release = asyncio.Event()

    async def _slow_to_wind_down() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    runnable.behaviours["on_running"] = _slow_to_wind_down
    await _bring_to_running(runnable)

    async def _caller() -> None:
        asyncio.current_task().cancel()
        await runnable.cancel()

    caller = asyncio.create_task(_caller())
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(caller, timeout=_TIMEOUT)
    release.set()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()
    assert runnable.status.state is State.CANCELLED
    assert "on_cancelled" not in runnable.calls


# A waiter cancelled in the same loop turn as the run it waits for ends cancelled is
# itself cancelled: its cancellation is not taken for the run's.
async def test_wait_until_stopped_keeps_a_cancellation_that_lands_as_the_run_ends(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    task = blocking_runnable._runtime_loop_task
    waiter = asyncio.create_task(blocking_runnable.wait_until_stopped())
    await _settle()

    def _cancel_waiter(_: asyncio.Task) -> None:
        waiter.cancel()

    task.add_done_callback(_cancel_waiter)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(waiter, timeout=_TIMEOUT)


# A cancel() whose caller is cancelled in the same loop turn as the run ends leaves the
# runnable CANCELLED by the time the caller sees its cancellation, not RUNNING with no
# run.
async def test_a_cancel_cancelled_as_the_run_ends_settles_at_once(
    runnable: _RecordingRunnable,
):
    release = asyncio.Event()

    async def _slow_to_wind_down() -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            await release.wait()
            raise

    runnable.behaviours["on_running"] = _slow_to_wind_down
    await _bring_to_running(runnable)
    task = runnable._runtime_loop_task
    seen: list[State] = []

    async def _caller() -> None:
        try:
            await runnable.cancel()
        except asyncio.CancelledError:
            seen.append(runnable.status.state)
            raise

    caller = asyncio.create_task(_caller())
    await _settle()
    task.add_done_callback(lambda _: caller.cancel())
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(caller, timeout=_TIMEOUT)
    assert seen == [State.CANCELLED]


async def test_a_start_timed_out_in_on_started_settles_as_well(
    runnable: _RecordingRunnable,
):
    runnable.behaviours["on_started"] = asyncio.Event().wait

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(runnable.start(), timeout=0.05)

    await asyncio.wait_for(runnable.wait_until_started(), timeout=_TIMEOUT)
    assert runnable.status.state is State.INITIALIZED


async def test_wait_until_stopped_returns_immediately_when_never_started(
    runnable: _RecordingRunnable,
):
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is State.INITIALIZED


# REGRESSION: wait_until_stopped() used to catch CancelledError indiscriminately, so a
# cancellation aimed at the CALLER was swallowed. Only the runtime task's own cancellation
# may be absorbed.
async def test_wait_until_stopped_propagates_the_callers_cancellation(
    blocking_runnable: _RecordingRunnable,
):
    await _bring_to_running(blocking_runnable)
    waiter = asyncio.create_task(blocking_runnable.wait_until_stopped())
    await _settle()

    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter

    assert waiter.cancelled()
    assert blocking_runnable.status.state is State.RUNNING


# ---------------------------------------------------------------------------
# reset()
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("state", _TERMINAL_STATES)
def test_reset_returns_a_terminal_runnable_to_initialized(
    runnable: _RecordingRunnable,
    state: State,
):
    _force_state(runnable, state)
    runnable.stop_event.set()

    runnable.reset()

    assert runnable.status.state is State.INITIALIZED
    assert runnable.status.error is None
    assert not runnable.stop_event.is_set()


def test_reset_is_idempotent(runnable: _RecordingRunnable):
    runnable.reset()
    runnable.reset()

    assert runnable.status.state is State.INITIALIZED


# REGRESSION: reset() is only legal from INITIALIZED or a terminal state. From STARTED it
# used to succeed and orphan the live runtime loop task (which then moved the freshly
# reset status back to RUNNING); from RUNNING and STOPPING it escaped as a bare
# AssertionError. It must refuse with a framework error and leave the runnable live.
@pytest.mark.parametrize("state", [State.STARTED, State.RUNNING, State.STOPPING])
async def test_reset_refuses_a_live_runnable(
    blocking_runnable: _RecordingRunnable,
    state: State,
):
    release_stop = asyncio.Event()
    blocking_runnable.behaviours["on_stopped"] = release_stop.wait
    await blocking_runnable.start()
    if state is not State.STARTED:
        await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)
    stopper = None
    if state is State.STOPPING:
        stopper = asyncio.create_task(blocking_runnable.stop())
        await _settle()

    with pytest.raises(frmwrk_excs.RunnableAlreadyRunningError):
        blocking_runnable.reset()

    assert blocking_runnable.status.state is state

    # Still live: it reaches RUNNING and stops cleanly through its own runtime loop.
    release_stop.set()
    if stopper is None:
        await asyncio.wait_for(blocking_runnable.wait_until_started(), timeout=_TIMEOUT)
        stopper = asyncio.create_task(blocking_runnable.stop())
    await asyncio.wait_for(stopper, timeout=_TIMEOUT)
    await asyncio.wait_for(blocking_runnable.wait_until_stopped(), timeout=_TIMEOUT)
    assert blocking_runnable.status.state is State.STOPPED


# ---------------------------------------------------------------------------
# concurrency
# ---------------------------------------------------------------------------


# CONTRACT: lifecycle operations must be concurrency safe. The precondition guards are
# separated from their state changes by awaits, so overlapping calls must be serialized
# internally; exactly one wins and the loser gets a clean framework error.
async def test_concurrent_starts_leave_exactly_one_winner(
    blocking_runnable: _RecordingRunnable,
):
    results = await asyncio.gather(
        blocking_runnable.start(),
        blocking_runnable.start(),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1
    assert isinstance(failures[0], frmwrk_excs.RunnableAlreadyRunningError)
    assert blocking_runnable.calls.count("on_started") == 1


@pytest.mark.parametrize("operations", [("stop", "cancel"), ("cancel", "stop")])
async def test_concurrent_stop_and_cancel_leave_exactly_one_winner(
    blocking_runnable: _RecordingRunnable,
    operations: tuple[str, str],
):
    await _bring_to_running(blocking_runnable)
    # Force the two operations to interleave by making the stop hook yield.
    blocking_runnable.behaviours["on_stopped"] = lambda: asyncio.sleep(0)

    results = await asyncio.gather(
        *(getattr(blocking_runnable, operation)() for operation in operations),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert len(failures) == 1
    assert isinstance(failures[0], frmwrk_excs.RunnableNotRunningError)
    assert blocking_runnable.status.state in (State.STOPPED, State.CANCELLED)


# REGRESSION (F-lock): a runnable that finishes on_running() under its own steam while a
# stop() is in flight used to corrupt the status: the resuming runtime loop took the
# completion branch and attempted the illegal STOPPING -> COMPLETED edge, dragging the
# runnable to FATAL. Releasing on_running() from inside on_stopped() makes the
# interleaving deterministic rather than timing dependent.
async def test_stop_racing_natural_completion_does_not_corrupt_the_status(
    runnable: _RecordingRunnable,
):
    release = asyncio.Event()
    runnable.behaviours["on_running"] = release.wait

    async def _release_then_yield() -> None:
        release.set()
        await _settle(3)

    runnable.behaviours["on_stopped"] = _release_then_yield
    await _bring_to_running(runnable)

    results = await asyncio.gather(runnable.stop(), return_exceptions=True)
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await _settle()

    assert not any(isinstance(result, AssertionError) for result in results)
    assert runnable.status.state in _TERMINAL_STATES
    assert runnable.status.state is not State.FATAL


# CONTRACT: a start() after a stop waits for the stopped run's on_running() to drain, and
# waits without the lifecycle lock, so the new run cannot overlap the old one. The old
# run, seeing stop_event cleared by the new start and the new run's RUNNING state, would
# otherwise take the completion branch.
async def test_start_waits_for_a_stopped_run_to_drain_without_the_lock(
    runnable: _RecordingRunnable,
):
    drained = asyncio.Event()

    async def _drain_slowly() -> None:
        await runnable.stop_event.wait()
        await drained.wait()

    runnable.behaviours["on_running"] = _drain_slowly
    await _bring_to_running(runnable)
    await runnable.stop()

    restart = asyncio.ensure_future(runnable.start())
    await _settle()
    assert not restart.done()
    assert not runnable._lifecycle_lock.locked()
    # The old run's handle cannot be reset away while it drains.
    with pytest.raises(frmwrk_excs.RunnableAlreadyRunningError):
        runnable.reset()

    runnable.behaviours["on_running"] = runnable.stop_event.wait
    drained.set()
    await asyncio.wait_for(restart, timeout=_TIMEOUT)
    await asyncio.wait_for(runnable.wait_until_started(), timeout=_TIMEOUT)
    await _settle()

    assert runnable.status.state is State.RUNNING
    assert "on_completed" not in runnable.calls
    await runnable.cancel()


# CONTRACT: a start() whose wait for an undrained run is cancelled leaves the runnable
# as it was, with the lifecycle lock free.
async def test_a_cancelled_start_waiting_for_a_drain_changes_nothing(
    runnable: _RecordingRunnable,
):
    never = asyncio.Event()
    runnable.behaviours["on_running"] = never.wait
    await _bring_to_running(runnable)
    await runnable.stop()

    restart = asyncio.ensure_future(runnable.start())
    await _settle()
    restart.cancel()
    with pytest.raises(asyncio.CancelledError):
        await restart

    assert runnable.status.state is State.STOPPED
    assert not runnable._lifecycle_lock.locked()
    never.set()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)


# ---------------------------------------------------------------------------
# ExtensionMetadata
#
# These call the private `_validate_metadata()` directly. Every domain base class
# (BasePlugin, BaseEventHook, the agent and listener templates) runs it from its own
# `__init_subclass__`, but the shared ExtensionMetadata core has no public trigger, and
# going through one domain would test that domain's wiring rather than the core rules.
# ---------------------------------------------------------------------------


def test_metadata_normalizes_a_fully_populated_declaration():
    class _Extension(ExtensionMetadata):
        label = "my-extension"
        name = "My Extension"
        description = "does things"
        version = "1.2.3"
        compatible_framework_version = ">=1.0,<2.0"
        authors = {"someone"}
        extension_dependencies = {"other-extension>=2.0"}

    _Extension._validate_metadata()

    assert _Extension.label == "my-extension"
    assert _Extension.name == "My Extension"
    assert _Extension.version == version.Version("1.2.3")
    assert _Extension.compatible_framework_version == specifiers.SpecifierSet(
        ">=1.0,<2.0",
    )
    assert _Extension.authors == {"someone"}
    assert _Extension.extension_dependencies == {
        requirements.Requirement("other-extension>=2.0")
    }
    # Seeded empty, populated later by the loader from the extension's pyproject.toml.
    assert _Extension.third_party_dependencies == set()


def test_metadata_defaults_name_to_label_and_empties_optional_collections():
    class _Extension(ExtensionMetadata):
        label = "minimal"

    _Extension._validate_metadata()

    assert _Extension.name == "minimal"
    assert _Extension.description == ""
    assert _Extension.version is None
    assert _Extension.compatible_framework_version is None
    assert _Extension.authors == set()
    assert _Extension.extension_dependencies == set()


def test_metadata_ignores_instance_annotations_but_checks_model_extensions():
    class _ExtendedMetadataModel(ExtensionMetadataModel):
        enabled: bool

    class _Extension(ExtensionMetadata):
        _extension_metadata_model = _ExtendedMetadataModel
        label = "with-instance-state"
        enabled = True
        connection: object

    _Extension._validate_metadata()
    assert _Extension.enabled is True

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
    extension_class = type("_Extension", (ExtensionMetadata,), dict(declaration))

    with pytest.raises(error) as exc_info:
        extension_class._validate_metadata()

    assert named in exc_info.value.message


@pytest.mark.parametrize(
    "label", ["a", "A1", "consortium.plugins.agent_report", "x-y_z.0"]
)
def test_metadata_accepts_a_valid_label(label: str):
    extension_class = type("_Extension", (ExtensionMetadata,), {"label": label})

    extension_class._validate_metadata()

    assert extension_class.label == label


def test_metadata_keeps_a_dependency_label_exactly_as_written():
    # Labels are matched exactly, so no PEP 503 normalization may change the name.
    class _Extension(ExtensionMetadata):
        label = "dependent"
        extension_dependencies = {"Other_Extension.Name>=1"}

    _Extension._validate_metadata()

    assert [dependency.name for dependency in _Extension.extension_dependencies] == [
        "Other_Extension.Name"
    ]


# CONTRACT: _validate_metadata() is idempotent. It normalizes the class attributes in
# place into the packaging objects the framework consumes, and a subclass of an already
# validated class is validated again by __init_subclass__ against the values it
# inherited, so those normalized values have to survive a second pass.
def test_metadata_validation_survives_revalidation_and_inheritance():
    class _Extension(ExtensionMetadata):
        label = "parent"
        version = "1.0.0"
        compatible_framework_version = ">=0.1.0a1"
        extension_dependencies = {"some-extension==1.0.0"}

    _Extension._validate_metadata()
    _Extension._validate_metadata()

    class _Subextension(_Extension):
        label = "child"

    _Subextension._validate_metadata()

    for validated in (_Extension, _Subextension):
        assert validated.version == version.Version("1.0.0")
        assert validated.compatible_framework_version == specifiers.SpecifierSet(
            ">=0.1.0a1"
        )
        assert validated.extension_dependencies == {
            requirements.Requirement("some-extension==1.0.0")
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


class _WidgetStartError(frmwrk_excs.RunnableStartError, _WidgetsFrameworkError):
    code = "WIDGET_START_ERROR"


class _WidgetStopError(frmwrk_excs.RunnableStopError, _WidgetsFrameworkError):
    code = "WIDGET_STOP_ERROR"


class _WidgetRuntimeError(frmwrk_excs.RunnableRuntimeError, _WidgetsFrameworkError):
    code = "WIDGET_RUNTIME_ERROR"


class _WidgetFatalError(frmwrk_excs.RunnableFatalError, _WidgetsFrameworkError):
    code = "WIDGET_FATAL_ERROR"


class _WidgetNotRunningError(
    frmwrk_excs.RunnableNotRunningError,
    _WidgetsFrameworkError,
):
    code = "WIDGET_NOT_RUNNING_ERROR"


class _WidgetAlreadyRunningError(
    frmwrk_excs.RunnableAlreadyRunningError,
    _WidgetsFrameworkError,
):
    code = "WIDGET_ALREADY_RUNNING_ERROR"


class _WidgetRunnable(_RecordingRunnable):
    _runnable_life_cycle_exceptions = RunnableLifeCycleExceptions(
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
def widget_runnable() -> _WidgetRunnable:
    widget = _WidgetRunnable()
    widget.behaviours["on_running"] = widget.stop_event.wait
    return widget


# REGRESSION: the domain error used to be produced by the domain base class catching the
# generic runnable error and re-raising, which fed an already formatted message back
# through a second template and nested the prefix ("Failed to start the widget X. Failed
# to start the runnable X. ..."). The life cycle now raises the domain class directly, so
# the prefix is applied exactly once.
#
# A signal error is part of the contract, so the domain error replaces it outright: the
# raising operations raise `from None` even when the signal error carries its own cause.
@pytest.mark.parametrize(
    ("hook", "signal_error", "domain_error"),
    [
        ("on_started", sig_excs.RunnableStartError, _WidgetStartError),
        ("on_stopped", sig_excs.RunnableStopError, _WidgetStopError),
        ("on_running", sig_excs.RunnableRuntimeError, _WidgetRuntimeError),
    ],
    ids=["start", "stop", "run"],
)
async def test_a_signal_error_becomes_the_domain_error_formatted_once(
    widget_runnable: _WidgetRunnable,
    hook: str,
    signal_error: type[Exception],
    domain_error: type[Exception],
):
    raised = signal_error(message="raw signal message.")
    raised.__cause__ = OSError("address already in use")
    widget_runnable.behaviours[hook] = _raises(raised)

    if hook == "on_started":
        with pytest.raises(domain_error) as exc_info:
            await widget_runnable.start()
        error = exc_info.value
    elif hook == "on_stopped":
        await _bring_to_running(widget_runnable)
        with pytest.raises(domain_error) as exc_info:
            await widget_runnable.stop()
        error = exc_info.value
    else:
        await widget_runnable.start()
        await asyncio.wait_for(widget_runnable.wait_until_stopped(), timeout=_TIMEOUT)
        error = widget_runnable.status.error
        assert isinstance(error, domain_error)

    assert error.__cause__ is None
    assert error.message.count("Failed to") == 1
    assert "the widget test-widget" in error.message
    assert error.message.endswith("raw signal message.")


async def test_fatal_error_is_raised_as_the_domain_error(
    widget_runnable: _WidgetRunnable,
):
    boom = ValueError("boom")
    widget_runnable.behaviours["on_started"] = _raises(boom)

    with pytest.raises(_WidgetFatalError) as exc_info:
        await widget_runnable.start()

    assert exc_info.value.__cause__ is boom
    assert exc_info.value.message.count("Failed to") == 1
    assert "the widget test-widget" in exc_info.value.message
    assert widget_runnable.status.error is exc_info.value


# The state guards carry no `error_message`, so they cannot nest, but they must still be
# raised as the domain class rather than the generic runnable class.
async def test_state_guards_raise_the_domain_error(
    widget_runnable: _WidgetRunnable,
):
    with pytest.raises(_WidgetNotRunningError):
        await widget_runnable.stop()

    with pytest.raises(_WidgetNotRunningError):
        await widget_runnable.cancel()

    await _bring_to_running(widget_runnable)

    with pytest.raises(_WidgetAlreadyRunningError):
        await widget_runnable.start()


# A domain that overrides only some slots keeps the generic error for the rest. This is
# the shape BaseAgentGeneratorBuildStep uses: a build step specific runtime error, generic
# runnable errors everywhere else.
async def test_partial_exception_set_falls_back_to_the_generic_errors():
    class _PartialRunnable(_RecordingRunnable):
        _runnable_life_cycle_exceptions = RunnableLifeCycleExceptions(
            runtime=_WidgetRuntimeError,
        )

    instance = _PartialRunnable()
    instance.behaviours["on_started"] = _raises(
        sig_excs.RunnableStartError(message="raw signal message."),
    )

    with pytest.raises(frmwrk_excs.RunnableStartError) as exc_info:
        await instance.start()

    assert not isinstance(exc_info.value, _WidgetsFrameworkError)
    assert "the runnable test-runnable" in exc_info.value.message

    # The failed signal start rolled back to INITIALIZED, so the runnable can be started
    # again directly.
    instance.behaviours["on_started"] = _raises(ValueError("boom"))

    with pytest.raises(frmwrk_excs.RunnableFatalError) as fatal_exc_info:
        await instance.start()

    assert not isinstance(fatal_exc_info.value, _WidgetsFrameworkError)


# ---------------------------------------------------------------------------
# Runs that fail while or after they are stopped
# ---------------------------------------------------------------------------


_RUN_FAILURES = pytest.mark.parametrize(
    ("failure", "expected_state", "hook"),
    [
        (ValueError("socket closed"), State.FATAL, "on_fatal"),
        (sig_excs.RunnableRuntimeError(message="lost"), State.ERRORED, "on_errored"),
    ],
    ids=["unhandled", "signalled"],
)


@_RUN_FAILURES
async def test_a_run_that_fails_while_on_stopped_works_does_not_fail_the_stop(
    runnable: _RecordingRunnable, failure, expected_state, hook
):
    closing = asyncio.Event()

    async def _run() -> None:
        await closing.wait()
        raise failure

    async def _on_stopped() -> None:
        closing.set()
        await runnable.wait_until_stopped()

    runnable.behaviours["on_running"] = _run
    runnable.behaviours["on_stopped"] = _on_stopped
    await _bring_to_running(runnable)

    await asyncio.wait_for(runnable.stop(), timeout=_TIMEOUT)

    assert runnable.status.state is expected_state
    assert runnable.calls.count(hook) == 1


async def test_a_stop_that_fails_after_the_run_did_is_reported(
    runnable: _RecordingRunnable,
):
    closing = asyncio.Event()

    async def _run() -> None:
        await closing.wait()
        raise ValueError("socket closed")

    async def _on_stopped() -> None:
        closing.set()
        await runnable.wait_until_stopped()
        raise OSError("close failed")

    runnable.behaviours["on_running"] = _run
    runnable.behaviours["on_stopped"] = _on_stopped
    await _bring_to_running(runnable)

    with pytest.raises(frmwrk_excs.RunnableFatalError) as exc_info:
        await asyncio.wait_for(runnable.stop(), timeout=_TIMEOUT)

    assert isinstance(exc_info.value.__cause__, OSError)
    assert runnable.status.error is exc_info.value


@_RUN_FAILURES
@pytest.mark.parametrize("stop_fails", [False, True])
async def test_a_run_that_fails_after_its_stop_reports_the_failure(
    runnable: _RecordingRunnable, stop_fails, failure, expected_state, hook
):
    async def _run() -> None:
        await runnable.stop_event.wait()
        raise failure

    runnable.behaviours["on_running"] = _run
    if stop_fails:
        runnable.behaviours["on_stopped"] = _raises(OSError("close failed"))
    await _bring_to_running(runnable)

    if stop_fails:
        with pytest.raises(frmwrk_excs.RunnableFatalError):
            await runnable.stop()
    else:
        await runnable.stop()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is expected_state
    assert hook in runnable.calls


async def test_on_completed_can_signal_a_runtime_error(runnable: _RecordingRunnable):
    runnable.behaviours["on_completed"] = _raises(
        sig_excs.RunnableRuntimeError(message="upload failed")
    )

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is State.ERRORED
    assert [error.detail for error in runnable.errored_with] == [{}]


# ---------------------------------------------------------------------------
# Cancellations
# ---------------------------------------------------------------------------


# The common mistake: cancel a worker and await it without catching its CancelledError.
async def _await_a_cancelled_worker() -> None:
    worker = asyncio.create_task(asyncio.sleep(60))
    await asyncio.sleep(0)
    worker.cancel()
    await worker


# A hook that ends with a CancelledError nobody aimed at its runnable has failed like one
# that raises anything else.
@pytest.mark.parametrize(
    ("hook", "operation"),
    [
        ("on_started", "start"),
        ("on_running", None),
        ("on_completed", None),
        ("on_errored", None),
        ("on_stopped", "stop"),
        ("on_cancelled", "cancel"),
    ],
)
async def test_a_hook_that_awaits_a_cancelled_task_goes_fatal(
    runnable: _RecordingRunnable, hook, operation
):
    if operation in ("stop", "cancel"):
        runnable.behaviours["on_running"] = runnable.stop_event.wait
        await _bring_to_running(runnable)
    if hook == "on_errored":
        runnable.behaviours["on_running"] = _raises(
            sig_excs.RunnableRuntimeError(message="lost connection")
        )
    runnable.behaviours[hook] = _await_a_cancelled_worker

    if operation is None:
        await runnable.start()
        await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)
    else:
        with pytest.raises(frmwrk_excs.RunnableFatalError):
            await getattr(runnable, operation)()

    assert runnable.status.state is State.FATAL
    assert runnable.calls.count("on_fatal") == 1


async def test_on_fatal_awaiting_a_cancelled_task_keeps_the_original_error(
    runnable: _RecordingRunnable,
):
    boom = ValueError("boom")
    runnable.behaviours["on_started"] = _raises(boom)
    runnable.behaviours["on_fatal"] = _await_a_cancelled_worker

    with pytest.raises(frmwrk_excs.RunnableFatalError) as exc_info:
        await runnable.start()

    assert exc_info.value.__cause__ is boom


# on_stopped() cancelling the worker that on_running() awaits is a way to end the run.
async def test_a_stop_can_end_the_run_by_cancelling_its_worker(
    runnable: _RecordingRunnable,
):
    worker = asyncio.create_task(asyncio.sleep(60))

    async def _run() -> None:
        await worker

    async def _on_stopped() -> None:
        worker.cancel()
        await runnable.wait_until_stopped()

    runnable.behaviours["on_running"] = _run
    runnable.behaviours["on_stopped"] = _on_stopped
    await _bring_to_running(runnable)

    await asyncio.wait_for(runnable.stop(), timeout=_TIMEOUT)

    assert runnable.status.state is State.STOPPED
    assert runnable.fatal_calls == []


async def test_a_cancelled_run_that_catches_the_cancellation_is_cancelled(
    runnable: _RecordingRunnable,
):
    async def _run() -> None:
        try:
            await runnable.stop_event.wait()
        except asyncio.CancelledError:
            pass

    runnable.behaviours["on_running"] = _run
    await _bring_to_running(runnable)

    await asyncio.wait_for(runnable.cancel(), timeout=_TIMEOUT)

    assert runnable.status.state is State.CANCELLED
    assert runnable.calls == ["on_started", "on_running", "on_cancelled"]


# ---------------------------------------------------------------------------
# Lifecycle calls from within a hook
# ---------------------------------------------------------------------------


# These hooks run while the runnable is being started, stopped or cancelled, so another
# such call from them could only wait for itself.
@pytest.mark.parametrize("call", ["start", "stop", "cancel"])
@pytest.mark.parametrize(
    ("hook", "operation"),
    [("on_started", "start"), ("on_stopped", "stop"), ("on_cancelled", "cancel")],
)
async def test_a_hook_that_calls_its_own_runnable_fails_instead_of_hanging(
    blocking_runnable: _RecordingRunnable, hook, operation, call
):
    if operation != "start":
        await _bring_to_running(blocking_runnable)
    blocking_runnable.behaviours[hook] = getattr(blocking_runnable, call)

    with pytest.raises(frmwrk_excs.RunnableFatalError) as exc_info:
        await asyncio.wait_for(getattr(blocking_runnable, operation)(), _TIMEOUT)
    assert isinstance(exc_info.value.__cause__, RuntimeError)

    del blocking_runnable.behaviours[hook]
    await asyncio.wait_for(blocking_runnable.wait_until_stopped(), timeout=_TIMEOUT)
    await asyncio.wait_for(_bring_to_running(blocking_runnable), timeout=_TIMEOUT)
    await blocking_runnable.stop()


# As the documentation shows: a task of its own waits for the failed run or start to end.
@pytest.mark.parametrize("failing_hook", ["on_started", "on_running"])
async def test_on_fatal_can_restart_the_runnable_from_another_task(
    blocking_runnable: _RecordingRunnable, failing_hook
):
    restarts = []

    def _on_fatal() -> None:
        if failing_hook == "on_started":
            del blocking_runnable.behaviours["on_started"]
        else:
            blocking_runnable.behaviours["on_running"] = (
                blocking_runnable.stop_event.wait
            )
        restarts.append(asyncio.create_task(blocking_runnable.start()))

    blocking_runnable.behaviours[failing_hook] = _raises(ValueError("boom"))
    blocking_runnable.behaviours["on_fatal"] = _on_fatal
    try:
        await blocking_runnable.start()
    except frmwrk_excs.RunnableFatalError:
        assert failing_hook == "on_started"
    await _settle()

    assert len(restarts) == 1
    await asyncio.wait_for(restarts[0], timeout=_TIMEOUT)
    await _settle()
    assert blocking_runnable.status.state is State.RUNNING
    await blocking_runnable.stop()


# ---------------------------------------------------------------------------
# Observers of runs that end on their own
# ---------------------------------------------------------------------------


# CONTRACT: observers are called when a run ends on its own, after the hook for the state
# it ends in, so that they see what the hook logged.
@pytest.mark.parametrize(
    ("behaviours", "expected_states"),
    [
        ({}, [State.COMPLETED]),
        (
            {"on_running": _raises(sig_excs.RunnableRuntimeError(message="lost"))},
            [State.ERRORED],
        ),
        ({"on_running": _raises(ValueError("boom"))}, [State.FATAL]),
        (
            {
                "on_running": _raises(sig_excs.RunnableRuntimeError(message="lost")),
                "on_errored": _raises(ValueError("boom")),
            },
            [State.ERRORED, State.FATAL],
        ),
        (
            {"on_completed": _raises(ValueError("boom"))},
            [State.FATAL],
        ),
        # Failures of a requested operation, which its caller is told about.
        ({"on_started": _raises(ValueError("boom"))}, []),
    ],
    ids=["completes", "errors", "crashes", "error-hook", "complete-hook", "start"],
)
async def test_observers_see_every_state_a_run_ends_in_on_its_own(
    runnable: _RecordingRunnable, behaviours, expected_states
):
    seen = []
    runnable._add_on_run_ended_callback(
        lambda state, error: seen.append((state, error, runnable.calls[-1]))
    )
    runnable.behaviours |= behaviours

    try:
        await runnable.start()
    except frmwrk_excs.RunnableFatalError:
        assert "on_started" in behaviours
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    hooks = {
        State.COMPLETED: "on_completed",
        State.ERRORED: "on_errored",
        State.FATAL: "on_fatal",
    }
    assert [state for state, _, _ in seen] == expected_states
    assert [hook for _, _, hook in seen] == [hooks[state] for state in expected_states]
    if seen:
        assert seen[-1][1] is runnable.status.error


async def test_an_observer_is_told_of_the_run_that_ended_not_the_next_one(
    blocking_runnable: _RecordingRunnable,
):
    seen = []
    blocking_runnable._add_on_run_ended_callback(
        lambda state, error: seen.append((state, error))
    )

    async def _restart() -> None:
        blocking_runnable.behaviours["on_running"] = blocking_runnable.stop_event.wait
        await blocking_runnable.start()

    blocking_runnable.behaviours["on_running"] = _raises(
        sig_excs.RunnableRuntimeError(message="lost")
    )
    blocking_runnable.behaviours["on_errored"] = _restart
    await blocking_runnable.start()
    await _settle()

    assert blocking_runnable.status.state is State.RUNNING
    assert seen == [(State.ERRORED, blocking_runnable.errored_with[0])]
    await blocking_runnable.stop()


async def test_observers_are_not_called_for_a_stop_or_a_cancel(
    blocking_runnable: _RecordingRunnable,
):
    calls = []
    blocking_runnable._add_on_run_ended_callback(lambda state, error: calls.append(1))

    for end in (blocking_runnable.stop, blocking_runnable.cancel):
        await _bring_to_running(blocking_runnable)
        await end()
        await asyncio.wait_for(blocking_runnable.wait_until_stopped(), _TIMEOUT)

    assert calls == []


async def test_a_failing_observer_affects_neither_the_runnable_nor_the_others(
    runnable: _RecordingRunnable,
):
    calls = []

    def _failing_observer(state, error) -> None:
        raise RuntimeError("observer exploded")

    runnable._add_on_run_ended_callback(_failing_observer)
    runnable._add_on_run_ended_callback(lambda state, error: calls.append(1))

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert runnable.status.state is State.COMPLETED
    assert runnable.fatal_calls == []
    assert calls == [1]


async def test_a_removed_observer_is_not_called(runnable: _RecordingRunnable):
    calls = []

    def _observe(state, error) -> None:
        calls.append(1)

    runnable._add_on_run_ended_callback(_observe)
    runnable._remove_on_run_ended_callback(_observe)

    await runnable.start()
    await asyncio.wait_for(runnable.wait_until_stopped(), timeout=_TIMEOUT)

    assert calls == []
