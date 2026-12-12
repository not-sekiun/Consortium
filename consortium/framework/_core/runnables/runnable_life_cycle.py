import abc
import asyncio
import enum
from dataclasses import dataclass

from consortium.api.models.enums import State
from consortium.framework._core.framework_exceptions import (
    extensions_framework_exceptions as frmwrk_excs,
)
from consortium.framework._core.runnables.runnable_status import Status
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
        # Serializes start()/stop()/cancel() so overlapping calls cannot both pass
        # their precondition guard: the precondition is re-checked under the lock so
        # exactly one wins and the loser gets a clean framework error.
        self._lifecycle_lock = asyncio.Lock()
        # Set once a start attempt has concluded, whether it reached RUNNING or failed
        # and rolled back. wait_until_started() blocks on this so a failed start cannot
        # leave a waiter spinning on the ambiguous INITIALIZED state.
        self._start_concluded = asyncio.Event()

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

            self.stop_event.clear()
            # A fresh start attempt is now pending. It concludes either when the runtime
            # loop reaches RUNNING or when this method fails and rolls back below.
            self._start_concluded.clear()

            self.status._transition_to_started()

            try:
                await self.on_started()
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
            self._lifecycle_lock.release()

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
                await self.on_stopped()
            except sig_excs.RunnableStopError as exc:
                # Refused: the event was never set, so on_running() is still parked and its
                # runtime task is still live. Restoring RUNNING leaves the runnable
                # exactly as it was, ready to be stopped again later.
                self.status._transition_to_running()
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
                fatal_error = await self._transition_to_fatal_and_notify(
                    exc=exc,
                    phase=RunnableLifeCyclePhase.STOP,
                )
                try:
                    await self._on_stop_committed()
                except Exception as hook_exc:
                    # The runnable's own failure is the one to report.
                    fatal_error.add_note(
                        f"Winding down the stopped run also failed: {hook_exc!r}"
                    )
                raise fatal_error from exc

            # Accepted: commit the stop. Only now release the parked on_running() so its
            # runtime loop can drain, then settle on STOPPED. The loop reads STOPPING (or
            # STOPPED), never RUNNING, so it skips the completion branch.
            self.stop_event.set()
            self.status._transition_to_stopped()
            await self._on_stop_committed()

    async def _on_stop_committed(self) -> None:
        """Framework hook: runs once a stop is committed, accepted or gone FATAL.

        It runs under the lifecycle lock, so a start() cannot begin a new run until it
        returns. A domain base class uses it to wind down what the run it stops still
        has going, without racing the next run for it.
        """
        return None

    async def cancel(self) -> None:
        async with self._lifecycle_lock:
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

            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

            # The task may have reached its own terminal state before the cancellation
            # landed (a natural completion racing the cancel). Accept whatever terminal
            # state it settled on and skip the hook.
            if self.status.state is not State.RUNNING:
                return

            self.status._transition_to_cancelled()

            try:
                await self.on_cancelled()
            except Exception as exc:
                fatal_error = await self._transition_to_fatal_and_notify(
                    exc=exc,
                    phase=RunnableLifeCyclePhase.CANCEL,
                )
                raise fatal_error from exc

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
        try:
            # Shield so a cancellation aimed at the caller of this coroutine does not
            # cascade into the runtime task: `await task` would otherwise cancel the
            # very task we are joining on.
            await asyncio.shield(task)
        except asyncio.CancelledError:
            # Absorb only the runtime task's own cancellation. If the task itself is not
            # cancelled the CancelledError targets the caller and must propagate.
            if task.cancelled():
                return
            raise

    def reset(self) -> None:
        # reset() is legal only from INITIALIZED or a terminal state. A live runnable
        # must be stopped or cancelled first; resetting it here would orphan the runtime
        # loop task, which would then transition the freshly reset status back to
        # RUNNING.
        # The same goes for a stopped run whose runtime loop is still draining.
        task = self._runtime_loop_task
        if self.status.state in (State.STARTED, State.RUNNING, State.STOPPING) or (
            task is not None and not task.done()
        ):
            raise self._runnable_life_cycle_exceptions.already_running(
                runnable_str=str(self),
            )
        self.status._transition_to_initialized()
        self.stop_event.clear()
        self._runtime_loop_task = None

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
            await self.on_fatal(exc=exc, phase=phase)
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
            await self.on_running()

            # The lifecycle state, not stop_event, decides whether this was a
            # completion. stop_event is purely a signalling primitive that stop() uses
            # to wake a blocked on_running(); a runnable never sets it itself. If a stop
            # (or any other terminal transition) is in progress the state has already
            # advanced past RUNNING, so the completion path is skipped. If the state is
            # still RUNNING then on_running() returning is a genuine completion.
            if self.status.state is State.RUNNING:
                self.status._transition_to_completed()
                await self.on_completed()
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
                await self.on_errored(error=runnable_runtime_error)
            except asyncio.CancelledError:
                raise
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
