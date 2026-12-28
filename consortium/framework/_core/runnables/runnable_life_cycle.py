import abc
import asyncio
import enum
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from loguru import logger

from consortium.api.models.enums import State
from consortium.framework._core.runnables.runnable_status import (
    LIVE_STATES,
    RunnableStatusError,
    Status,
)
from consortium.framework.framework_exceptions import (
    extensions_framework_exceptions as frmwrk_excs,
)
from consortium.framework.signal_exceptions import (
    _runnable_signal_exceptions as sig_excs,
)


# A per-domain set of the framework error classes raised by the lifecycle. The lifecycle
# raises from this set (via self._runnable_life_cycle_exceptions.<slot>) so a domain
# (listeners, plugins, agent generators) surfaces its own framework error types directly,
# without a base class catching the generic error and remapping it into a domain error.
#
# That remapping is what this set exists to prevent. The operation errors render their
# message from a template that embeds `error_message`, so re-wrapping an already
# constructed error passes a formatted message back through a second template and nests
# the prefix ("Failed to start the listener X. Failed to start the runnable X. ...").
# Raising the domain class here formats the message exactly once.
#
# Every slot defaults to the generic runnable framework error, so a domain that does not
# override a slot transparently raises the generic type. A domain opts in by constructing
# a RunnableLifeCycleExceptions with the slots it wants replaced by its own subclasses.
@dataclass(frozen=True)
class RunnableLifeCycleExceptions:
    start: type[frmwrk_excs.RunnableStartError] = frmwrk_excs.RunnableStartError
    stop: type[frmwrk_excs.RunnableStopError] = frmwrk_excs.RunnableStopError
    runtime: type[frmwrk_excs.RunnableRuntimeError] = frmwrk_excs.RunnableRuntimeError
    fatal: type[frmwrk_excs.RunnableFatalError] = frmwrk_excs.RunnableFatalError
    not_running: type[frmwrk_excs.RunnableNotRunningError] = (
        frmwrk_excs.RunnableNotRunningError
    )
    already_running: type[frmwrk_excs.RunnableAlreadyRunningError] = (
        frmwrk_excs.RunnableAlreadyRunningError
    )


# Provide the `on_fatal` handler with the lifecycle phase from which the transition to
# fatal occurred. Used primarily for logging.
class RunnableLifeCyclePhase(enum.StrEnum):
    START = enum.auto()
    RUNNING = enum.auto()
    STOP = enum.auto()
    CANCEL = enum.auto()
    ERROR = enum.auto()


# The verb phrase each phase contributes to a RunnableFatalError message, which
# reads "Failed to <operation> the <runnable type> <runnable>. ...". ERROR carries a
# whole phrase rather than a bare verb because the failure is in the error handler, not in
# an operation that was requested of the runnable.
_PHASE_TO_OPERATION_MAP = {
    RunnableLifeCyclePhase.START: "start",
    RunnableLifeCyclePhase.RUNNING: "run",
    RunnableLifeCyclePhase.STOP: "stop",
    RunnableLifeCyclePhase.CANCEL: "cancel",
    RunnableLifeCyclePhase.ERROR: "handle a runtime error within",
}


# How long an operator waits for a runnable to start, to stop or to end once cancelled.
_TRANSITION_TIMEOUT_SECONDS = 30.0


async def _wait_for_task(task: asyncio.Task) -> None:
    # Waits for a task to end, without passing a cancellation of the caller on to it.
    # `asyncio.wait` neither cancels the task nor raises the task's own cancellation,
    # so a CancelledError from here is always the caller's: one pending when this is
    # called, one that lands while it waits, or one that lands as the task ends. A
    # caller already cancelled before (a cancel() called from an `except
    # CancelledError` block, as a generator cancelling its build step does) waits as
    # usual. The task's own cancellation ends the wait quietly; its error is raised.
    await asyncio.wait((task,))
    if not task.cancelled():
        task.result()


# Awaits a hook. A CancelledError that comes from the hook's own code, such as awaiting a
# worker it has cancelled, is a failure of the hook and not a cancellation of its caller.
async def _run_hook(hook: Awaitable[None]) -> None:
    try:
        await hook
    except asyncio.CancelledError as exc:
        if asyncio.current_task().cancelling():
            raise
        raise RuntimeError("A task that it was waiting for was cancelled.") from exc


# A lock that refuses the task that already holds it, instead of leaving it to wait for
# itself forever: a hook that calls start(), stop() or cancel() on its own runnable.
class _LifecycleLock(asyncio.Lock):
    _holder: asyncio.Task | None = None

    async def acquire(self) -> bool:
        if self.locked() and self._holder is asyncio.current_task():
            raise RuntimeError(
                "A runnable cannot be started, stopped or cancelled from a hook that "
                "runs as part of its own start, stop or cancel. Do it from another task."
            )
        await super().acquire()
        self._holder = asyncio.current_task()
        return True


# Life cycles are abstractions of entities that can run separately from the event loop.
# They handle starting, stopping, cancelling and manage status transitions based on
# signalling errors raised from hook methods.
class RunnableLifeCycle(abc.ABC):
    # The set of framework errors this runnable's lifecycle raises. Defaults to the
    # generic runnable framework errors; a domain base class overrides slots with its
    # own subclasses so domain errors are raised directly instead of being remapped by
    # the base class.
    _runnable_life_cycle_exceptions = RunnableLifeCycleExceptions()

    def __init__(self):
        self.status = Status()
        self.stop_event = asyncio.Event()
        self._runtime_loop_task = None
        # How many starts were attempted. Tells one run from another.
        self._start_count = 0
        # Serializes start()/stop()/cancel() so overlapping calls cannot both pass
        # their precondition guard: the precondition is re-checked under the lock so
        # exactly one wins and the loser gets a clean framework error.
        self._lifecycle_lock = _LifecycleLock()
        # Set once a start attempt has concluded, whether it reached RUNNING or failed
        # and rolled back. wait_until_started() blocks on this so a failed start cannot
        # leave a waiter spinning on the ambiguous INITIALIZED state.
        self._start_concluded = asyncio.Event()
        # Around the on_started() of the start under way, for _cancel_pending_start().
        self._start_timeout: asyncio.Timeout | None = None
        # Set by the server on a runnable that it unloads, which refuses every start.
        self._is_unloaded = False
        # Internal framework observers called when a run ends on its own: COMPLETED,
        # ERRORED or FATAL. Registered by owning services (e.g. ListenersService,
        # AgentGeneratorsService) so server events fire even when a subclass overrides
        # a hook without calling `super()`.
        self._on_run_ended_callbacks: list[
            Callable[[State, RunnableStatusError | None], None]
        ] = []

    @abc.abstractmethod
    async def on_started(self) -> None: ...

    @abc.abstractmethod
    async def on_running(self) -> None: ...

    @abc.abstractmethod
    async def on_completed(self) -> None: ...

    @abc.abstractmethod
    async def on_stopped(self) -> None: ...

    @abc.abstractmethod
    async def on_cancelled(self) -> None: ...

    @abc.abstractmethod
    async def on_errored(self, error: frmwrk_excs.RunnableRuntimeError) -> None: ...

    @abc.abstractmethod
    async def on_fatal(
        self,
        exc: Exception,
        phase: RunnableLifeCyclePhase,
    ) -> None: ...

    async def start(self) -> None:
        await self._acquire_lifecycle_lock_once_previous_run_ends()
        try:
            if self.status.state in (State.RUNNING, State.STARTED):
                raise self._runnable_life_cycle_exceptions.already_running(
                    runnable_str=str(self),
                )
            if self._is_unloaded:
                raise self._runnable_life_cycle_exceptions.start(
                    runnable_str=str(self),
                    error_message="It is unloaded, or being unloaded.",
                    detail={},
                )

            self.stop_event.clear()
            # A fresh start attempt is now pending. It concludes either when the runtime
            # loop reaches RUNNING or when this method fails and rolls back below.
            self._start_concluded.clear()

            self.status._transition_to_started()
            self._start_count += 1

            try:
                await self._run_start_hook()
            except sig_excs.RunnableStartError as exc:
                self.status._transition_to_initialized()
                self._start_concluded.set()
                # `error_message` must always be a raw signal message, never another
                # framework error's already formatted `.message`. This is the only place
                # a start failure is wrapped, so the prefix cannot be applied twice.
                # Chain rather than sever: the signal exception (and whatever it was
                # itself raised from) stays reachable as __cause__ for tracebacks and
                # logs, while `.message` remains the single line the API serializes.
                raise self._runnable_life_cycle_exceptions.start(
                    runnable_str=str(self),
                    error_message=exc.message,
                    detail=exc.detail,
                ) from None
            except Exception as exc:
                self._start_concluded.set()
                fatal_error = await self._transition_to_fatal_and_notify(
                    exc=exc,
                    phase=RunnableLifeCyclePhase.START,
                )
                # Chain rather than sever: the fatal error is the single formatted line
                # the API and logs render and the closed contract callers catch, while the
                # exception that actually killed the runnable stays reachable as
                # __cause__ so its traceback survives server side.
                raise fatal_error from exc
            except BaseException:
                # A start that is cancelled (by its caller, or by a timeout) never
                # reached RUNNING and is not a failure of the runnable's own. Settle it
                # as a refused start is settled, so the runnable can be started again
                # and nothing waiting in wait_until_started() is left waiting for a
                # start that has ended. The cancellation is re-raised unchanged.
                self.status._transition_to_initialized()
                self._start_concluded.set()
                raise

            self._runtime_loop_task = asyncio.create_task(self._runtime_loop())
            self._runtime_loop_task.add_done_callback(self._clear_runtime_loop_task)
        finally:
            self._start_timeout = None
            self._lifecycle_lock.release()

    async def _run_start_hook(self) -> None:
        try:
            # Without a limit of its own: _cancel_pending_start() ends it.
            async with asyncio.timeout(None) as self._start_timeout:
                await _run_hook(self.on_started())
        except TimeoutError:
            if not self._start_timeout.expired():
                raise
            raise sig_excs.RunnableStartError(
                "It was cancelled because it did not finish starting in time."
            ) from None

    async def _start_within_time_limit(self, blocking: bool) -> None:
        """Framework hook: `start()` as an operator asks for it, refused if it takes too long.

        One whose on_started() does not return is INITIALIZED again afterwards.
        """
        try:
            async with asyncio.timeout(_TRANSITION_TIMEOUT_SECONDS):
                await self.start()
                if blocking:
                    await self.wait_until_started()
        except TimeoutError:
            error_message = (
                f"It did not start within {_TRANSITION_TIMEOUT_SECONDS:g} seconds."
            )
            if self._is_in_use():
                # The start never began: it waited for the last run to end.
                error_message += " Its last run is still going: cancel it first."
            raise self._runnable_life_cycle_exceptions.start(
                runnable_str=str(self),
                error_message=error_message,
                detail={},
            ) from None

    async def _cancel_pending_start(self) -> None:
        """Framework hook: ends a start whose on_started() does not return.

        The caller of `start()` gets a start error and the runnable is INITIALIZED again.
        This waits until it is, so the caller bounds the wait.
        """
        if self.status.state is not State.STARTED:
            return
        # None once on_started() is done: the start is about to conclude by itself.
        if self._start_timeout is not None and not self._start_timeout.expired():
            self._start_timeout.reschedule(asyncio.get_running_loop().time())
        await self._start_concluded.wait()

    async def _acquire_lifecycle_lock_once_previous_run_ends(self) -> None:
        # A stopped run's on_running() may still be draining after stop() returns. A new
        # run must not begin under it: clearing stop_event would keep it going, and it
        # would then read the new run's RUNNING state as its own completion. It is
        # waited for without the lock held, so a run that never drains (an on_running()
        # that ignores stop_event) holds up only this start(), which its caller can
        # cancel, and not every later lifecycle call.
        while True:
            await self._lifecycle_lock.acquire()
            previous_run = self._runtime_loop_task
            if (
                self.status.state in (State.RUNNING, State.STARTED)
                or previous_run is None
                or previous_run.done()
                # Started from within its own run: it cannot wait for itself.
                or previous_run is asyncio.current_task()
            ):
                return
            self._lifecycle_lock.release()
            await asyncio.wait([previous_run])

    async def stop(self) -> None:
        async with self._lifecycle_lock:
            if self.status.state != State.RUNNING:
                raise self._runnable_life_cycle_exceptions.not_running(
                    runnable_str=str(self),
                )

            # Move to STOPPING before anything else: the state (not stop_event) is what
            # the runtime loop reads to tell a stop-in-progress from a natural completion,
            # so it must already read STOPPING before on_running() can ever be released.
            self.status._transition_to_stopping()

            # stop_event is the wake signal for a parked on_running(); on_stopped() is the
            # guard that may still refuse the stop. Do NOT set the event before the guard:
            # while a refusal is still possible the parked on_running() must stay parked,
            # so a refusal can restore a genuinely live RUNNING runnable with its runtime
            # task intact. Setting it up front would let an async on_stopped() suspend, the
            # runtime loop drain on_running() to completion, and a following refusal roll
            # back to RUNNING with no live runtime task.
            try:
                await _run_hook(self.on_stopped())
            except sig_excs.RunnableStopError as exc:
                # Refused: the event was never set, so on_running() is still parked and its
                # runtime task is still live. Restoring RUNNING leaves the runnable
                # exactly as it was, ready to be stopped again later.
                self._roll_back_uncommitted_stop()
                raise self._runnable_life_cycle_exceptions.stop(
                    runnable_str=str(self),
                    error_message=exc.message,
                    detail=exc.detail,
                ) from None
            except Exception as exc:
                # Fatal: the runnable is going down, but on_running() is still parked on
                # stop_event and its runtime task would otherwise hang forever behind the
                # FATAL state. Release it so the runtime loop can unwind. The FATAL
                # transition runs synchronously before any await, so the loop never
                # observes RUNNING and cannot take the completion branch.
                self.stop_event.set()
                try:
                    fatal_error = await self._transition_to_fatal_and_notify(
                        exc=exc,
                        phase=RunnableLifeCyclePhase.STOP,
                    )
                finally:
                    # Also when a time limit ends this call in on_fatal().
                    try:
                        await self._on_stop_committed()
                    except Exception as hook_exc:
                        # The runnable's own failure is the one to report.
                        self.status.error.add_note(
                            f"Winding down the stopped run also failed: {hook_exc!r}"
                        )
                raise fatal_error from exc
            except BaseException:
                # Cancelled (by its caller, or by a timeout such as an unload's) before
                # on_stopped() decided: the stop is not committed. The event was never
                # set, so on_running() is still parked and its runtime task live, as
                # after a refusal: restore RUNNING, so the runnable can be stopped or
                # cancelled again, instead of leaving it STOPPING with its loop running.
                # The cancellation is re-raised unchanged.
                self._roll_back_uncommitted_stop()
                raise

            # Accepted: commit the stop. Only now release the parked on_running() so its
            # runtime loop can drain, then settle on STOPPED. The loop reads STOPPING (or
            # STOPPED), never RUNNING, so it skips the completion branch. A run that
            # failed while on_stopped() was working stays ERRORED or FATAL.
            self.stop_event.set()
            if self.status.state is State.STOPPING:
                self.status._transition_to_stopped()
            await self._on_stop_committed()

    async def _stop_within_time_limit(self, blocking: bool) -> None:
        """Framework hook: `stop()` as an operator asks for it, refused if it takes too long.

        One whose on_stopped() does not return is RUNNING again afterwards, and one whose
        run does not end (which only `blocking` waits for) STOPPED. Both can be cancelled.
        """
        try:
            async with asyncio.timeout(_TRANSITION_TIMEOUT_SECONDS):
                await self.stop()
                if blocking:
                    await self.wait_until_stopped()
        except TimeoutError:
            raise self._runnable_life_cycle_exceptions.stop(
                runnable_str=str(self),
                error_message=(
                    f"It did not stop within {_TRANSITION_TIMEOUT_SECONDS:g} seconds. "
                    f"Cancel it to end it without waiting."
                ),
                detail={},
            ) from None

    def _roll_back_uncommitted_stop(self) -> None:
        # A stop refused or cancelled in on_stopped() was never committed. The run may
        # have ended on its own meanwhile: on_running() raising takes it FATAL, which is
        # left as it is; on_running() returning ends the run with no live task, so it
        # settles on STOPPED, not on a RUNNING nothing runs.
        if self.status.state is not State.STOPPING:
            return
        task = self._runtime_loop_task
        if task is not None and not task.done():
            self.status._transition_to_running()
        else:
            self.status._transition_to_stopped()

    async def _on_stop_committed(self) -> None:
        """Framework hook: runs once a stop is committed, accepted or gone FATAL.

        It runs under the lifecycle lock, so a start() cannot begin a new run until it
        returns. A domain base class uses it to wind down what the run it stops still
        has going, without racing the next run for it.
        """
        return None

    async def cancel(self) -> None:
        async with self._lifecycle_lock:
            # A run that goes on after it was stopped, or a hook that does not return at
            # the end of one, would hold up the next start forever.
            if await self._cancel_run_still_draining():
                return
            if self.status.state != State.RUNNING:
                raise self._runnable_life_cycle_exceptions.not_running(
                    runnable_str=str(self),
                )

            task = self._runtime_loop_task

            # State is RUNNING under the lock, so the runtime loop has not finished and
            # its task is live (the loop always transitions away from RUNNING before its
            # task completes). Guard against a missing task defensively all the same.
            if task is None or task.done():
                self.status._transition_to_cancelled()
                return

            # This call settles the run now, not an earlier cancel() that gave up on it.
            task.remove_done_callback(self._settle_abandoned_cancel)
            task.cancel()
            try:
                # Shielded, so a cancellation of this call (a timeout around it, say)
                # ends the wait at once instead of waiting for a run that ignores its
                # cancellation, and is told apart from the run's own.
                await _wait_for_task(task)
            except asyncio.CancelledError:
                # This call was cancelled while the run winds down: neither wait for it
                # nor run on_cancelled. The run is cancelled all the same, and settles
                # on CANCELLED when it ends (now, if it already has: a callback added
                # to a done task would only run in a later loop turn).
                if task.done():
                    self._settle_abandoned_cancel(task)
                else:
                    task.add_done_callback(self._settle_abandoned_cancel)
                raise

            # The task may have reached its own terminal state before the cancellation
            # landed (a natural completion racing the cancel). Accept whatever terminal
            # state it settled on and skip the hook.
            if self.status.state is not State.RUNNING:
                return

            self.status._transition_to_cancelled()

            try:
                await _run_hook(self.on_cancelled())
            except Exception as exc:
                fatal_error = await self._transition_to_fatal_and_notify(
                    exc=exc,
                    phase=RunnableLifeCyclePhase.CANCEL,
                )
                raise fatal_error from exc

    async def _cancel_within_time_limit(self, blocking: bool) -> None:
        """Framework hook: `cancel()` as an operator asks for it, given up on after a while.

        One whose run ignores the cancellation settles on CANCELLED if it ends later.
        """
        try:
            async with asyncio.timeout(_TRANSITION_TIMEOUT_SECONDS):
                await self.cancel()
                if blocking:
                    await self.wait_until_stopped()
        except TimeoutError:
            raise self._runnable_life_cycle_exceptions.stop(
                runnable_str=str(self),
                error_message=(
                    f"It was cancelled, but did not end within "
                    f"{_TRANSITION_TIMEOUT_SECONDS:g} seconds."
                ),
                detail={},
            ) from None

    def _settle_abandoned_cancel(self, task: asyncio.Task) -> None:
        # The run a cancel() stopped waiting for has ended. Unless it settled on its own
        # (or a new run began), it is CANCELLED, without on_cancelled.
        if self.status.state is State.RUNNING and self._runtime_loop_task in (
            None,
            task,
        ):
            self.status._transition_to_cancelled()

    async def _cancel_run_still_draining(self) -> bool:
        """Framework hook: cancels a run that goes on after it was stopped or has ended.

        A committed stop (STOPPED) or a stop gone FATAL releases on_running(), which is
        then meant to return; one that does not (it ignores stop_event, or is stuck in
        I/O) runs on. So does a run whose on_completed(), on_errored() or on_fatal() does
        not return. This cancels it and waits for it, shielded, so the caller bounds the
        wait. The state is left as it is. Returns whether there was such a run; does
        nothing to a RUNNING runnable, which `cancel()` is for.
        """
        task = self._runtime_loop_task
        # Only a run already let go of: in any other state the task is a live run (or
        # one a concurrent start() is beginning) that is not this method's to cancel.
        if (
            task is None
            or task.done()
            or self.status.state in (State.INITIALIZED, *LIVE_STATES)
            # Called from a hook at the end of the run, which cannot wait for itself.
            or task is asyncio.current_task()
        ):
            return False
        task.cancel()
        await _wait_for_task(task)
        return True

    async def wait_until_started(self) -> None:
        # RUNNING or any state past it (STOPPING, terminal) means there is nothing left
        # to wait on. INITIALIZED and STARTED are the only pending-start states.
        if self.status.state not in (State.INITIALIZED, State.STARTED):
            return
        # A start is pending or in progress. Block until it concludes rather than
        # polling on state identity, since a failed start rolls back to the same
        # INITIALIZED state it started from.
        await self._start_concluded.wait()

    async def wait_until_stopped(self) -> None:
        task = self._runtime_loop_task
        # No live task means the runnable either never started or has already come to
        # rest (the done callback nulls the handle on completion). Either way there is
        # nothing to join on.
        if task is None:
            return
        # A cancellation aimed at the caller of this coroutine does not cascade into
        # the runtime task, and the runtime task's own cancellation is absorbed. One of
        # the caller always propagates, even when it lands as the task ends.
        await _wait_for_task(task)

    # Whether it can be neither reset, changed nor removed. That goes for a stopped run
    # that is still draining too: nothing could end the run of a removed runnable.
    def _is_in_use(self) -> bool:
        task = self._runtime_loop_task
        return self.status.state in LIVE_STATES or (
            task is not None and not task.done()
        )

    def reset(self) -> None:
        # reset() is legal only from INITIALIZED or a terminal state. A live runnable
        # must be stopped or cancelled first; resetting it here would orphan the runtime
        # loop task, which would then transition the freshly reset status back to
        # RUNNING.
        if self._is_in_use():
            raise self._runnable_life_cycle_exceptions.already_running(
                runnable_str=str(self),
            )
        self.status._transition_to_initialized()
        self.stop_event.clear()
        self._runtime_loop_task = None

    def _add_on_run_ended_callback(
        self, callback: Callable[[State, RunnableStatusError | None], None]
    ) -> None:
        """Framework hook: register a callback for when a run ends on its own.

        It is called with the state (COMPLETED, ERRORED or FATAL) and its error, after the
        hook for that state. A failure of a requested start, stop or cancel is not reported.
        """
        self._on_run_ended_callbacks.append(callback)

    def _remove_on_run_ended_callback(
        self, callback: Callable[[State, RunnableStatusError | None], None]
    ) -> None:
        """Framework hook: unregister a callback registered for when a run ends."""
        self._on_run_ended_callbacks.remove(callback)

    # The state and error are passed on because the hook may have started the next run.
    def _notify_run_ended(
        self, state: State, error: RunnableStatusError | None
    ) -> None:
        # Isolate callback failures so a broken observer never corrupts the runnable's
        # state or escapes the runtime loop task.
        for callback in self._on_run_ended_callbacks:
            try:
                callback(state, error)
            except Exception as exc:
                getattr(self, "logger", logger).opt(exception=exc).error(
                    "Run ended callback failed for {}: {}: {}",
                    self,
                    type(exc).__name__,
                    exc,
                )

    def _construct_runnable_runtime_error_from_framework_runtime_error(
        self,
        error: sig_excs.RunnableRuntimeError,
    ) -> frmwrk_excs.RunnableRuntimeError:
        return self._runnable_life_cycle_exceptions.runtime(
            runnable_str=str(self),
            error_message=error.message,
            detail=error.detail,
        )

    def _construct_runnable_fatal_error(
        self,
        exc: Exception,
        phase: RunnableLifeCyclePhase,
    ) -> frmwrk_excs.RunnableFatalError:
        return self._runnable_life_cycle_exceptions.fatal(
            runnable_str=str(self),
            operation=_PHASE_TO_OPERATION_MAP[phase],
            phase=str(phase),
            underlying_exception=exc,
        )

    # Returns the error it stored on the status so `start()`, `stop()` and `cancel()` can
    # raise the very object the runnable now carries: the caller and the status report
    # the same failure rather than two descriptions of it. The runtime loop has no caller
    # to raise to and discards the return value.
    async def _transition_to_fatal_and_notify(
        self,
        exc: Exception,
        phase: RunnableLifeCyclePhase,
    ) -> frmwrk_excs.RunnableFatalError:
        fatal_error = self._construct_runnable_fatal_error(
            exc=exc,
            phase=phase,
        )
        self.status._transition_to_fatal(error=fatal_error)
        await self._invoke_fatal_hook(exc=exc, phase=phase)
        # The other phases fail an operation whose caller gets the error.
        if phase in (RunnableLifeCyclePhase.RUNNING, RunnableLifeCyclePhase.ERROR):
            self._notify_run_ended(state=State.FATAL, error=fatal_error)
        return fatal_error

    async def _invoke_fatal_hook(
        self,
        exc: Exception,
        phase: RunnableLifeCyclePhase,
    ) -> None:
        # on_fatal() is the last resort handler. If it raises, the failure must never
        # propagate (in the runtime loop task nobody would retrieve it) and must never
        # recurse back into on_fatal(). The runnable stays FATAL carrying the original
        # error, with the secondary failure recorded on it so it is not lost.
        try:
            await _run_hook(self.on_fatal(exc=exc, phase=phase))
        except Exception as handler_exc:
            # Record the secondary failure on the stored error rather than losing it. It
            # cannot go on `__cause__`: `start()`, `stop()` and `cancel()` raise the
            # stored error `from` the exception that killed the runnable, so a handler
            # failure chained there would be overwritten moments later.
            # TODO: surface this handler error through Status.to_json() once the shape for
            # exposing chained exceptions is decided.
            if isinstance(self.status.error, frmwrk_excs.RunnableFatalError):
                self.status.error.fatal_hook_error = handler_exc

    async def _runtime_loop(self) -> None:
        try:
            self.status._transition_to_running()
            # A start attempt has now reached RUNNING; release any wait_until_started().
            self._start_concluded.set()
            try:
                await self.on_running()
            except asyncio.CancelledError as exc:
                # Nobody cancelled this run, so it failed, unless it is being stopped: a
                # worker that on_stopped() cancelled is a way to end it.
                if (
                    self.status.state is not State.RUNNING
                    or asyncio.current_task().cancelling()
                ):
                    raise
                raise RuntimeError(
                    "A task that it was waiting for was cancelled."
                ) from exc

            # The lifecycle state, not stop_event, decides whether this was a
            # completion. stop_event is purely a signalling primitive that stop() uses
            # to wake a blocked on_running(); a runnable never sets it itself. If a stop
            # (or any other terminal transition) is in progress the state has already
            # advanced past RUNNING, so the completion path is skipped. If the state is
            # still RUNNING then on_running() returning is a genuine completion, unless
            # it caught the cancellation of a cancel(), which settles the state itself.
            if (
                self.status.state is State.RUNNING
                and not asyncio.current_task().cancelling()
            ):
                self.status._transition_to_completed()
                await _run_hook(self.on_completed())
                self._notify_run_ended(state=State.COMPLETED, error=None)
        except asyncio.CancelledError:
            # Re-raise so the task is genuinely cancelled (task.cancelled() is True and
            # awaiting it raises), which is what cancel() relies on to reach CANCELLED.
            raise
        except sig_excs.RunnableRuntimeError as signal_exc:
            runnable_runtime_error = (
                self._construct_runnable_runtime_error_from_framework_runtime_error(
                    error=signal_exc,
                )
            )
            self.status._transition_to_errored(error=runnable_runtime_error)
            try:
                try:
                    await _run_hook(self.on_errored(error=runnable_runtime_error))
                finally:
                    self._notify_run_ended(
                        state=State.ERRORED, error=runnable_runtime_error
                    )
            except Exception as hook_exc:
                await self._transition_to_fatal_and_notify(
                    exc=hook_exc,
                    phase=RunnableLifeCyclePhase.ERROR,
                )
        except Exception as unhandled_exc:
            await self._transition_to_fatal_and_notify(
                exc=unhandled_exc,
                phase=RunnableLifeCyclePhase.RUNNING,
            )

    def _clear_runtime_loop_task(self, task: asyncio.Task) -> None:
        # Only its own handle: a later run's task may have replaced it.
        if self._runtime_loop_task is task:
            self._runtime_loop_task = None
