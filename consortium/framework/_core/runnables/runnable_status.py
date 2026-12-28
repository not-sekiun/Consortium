import copy

from consortium.api.models.enums import State
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    RunnableFatalError,
    RunnableRuntimeError,
)

# The error types a status can carry. ERRORED carries a RunnableRuntimeError (a failure
# the runnable signalled deliberately) and FATAL carries a RunnableFatalError (an
# unhandled exception that escaped a life cycle hook), so the stored error's type
# identifies which of the two terminal failure states the runnable is in.
RunnableStatusError = RunnableRuntimeError | RunnableFatalError


# The states in which a runnable is starting, running or stopping.
LIVE_STATES = frozenset({State.STARTED, State.RUNNING, State.STOPPING})


class Status:
    """The state of a runnable, and the error that ended its last run.

    Attributes:
        state: The current state.
        error: A `RunnableRuntimeError` when the state is `ERRORED`, a
            `RunnableFatalError` when it is `FATAL`, and otherwise `None`.
    """

    _valid_state_transitions = {
        # `reset()` can be called on an INITIALIZED runnable to re-initialize it.
        # `reset()` should be idempotent so we allow transitioning from INITIALIZED to
        # INITIALIZED.
        State.INITIALIZED: {State.INITIALIZED, State.STARTED},
        State.STARTED: {
            State.INITIALIZED,
            State.RUNNING,
            State.FATAL,
        },
        State.RUNNING: {
            # `stop()` always routes through STOPPING, so RUNNING never transitions
            # straight to STOPPED.
            State.COMPLETED,
            State.STOPPING,
            State.CANCELLED,
            State.ERRORED,
            State.FATAL,
        },
        State.COMPLETED: {
            State.INITIALIZED,
            State.STARTED,
            # `on_completed()` failed.
            State.ERRORED,
            State.FATAL,
        },
        State.STOPPING: {
            State.STOPPED,
            # The run failed while `on_stopped()` was working.
            State.ERRORED,
            State.FATAL,
            # A stop that is refused by a signalling `on_stopped()`, or cancelled while
            # it runs, rolls back to RUNNING, mirroring how a refused or cancelled
            # `start()` rolls back to INITIALIZED.
            State.RUNNING,
        },
        State.STOPPED: {
            State.INITIALIZED,
            State.STARTED,
            # The run failed while it was finishing.
            State.ERRORED,
            State.FATAL,
        },
        State.CANCELLED: {
            State.INITIALIZED,
            State.STARTED,
            State.FATAL,
        },
        State.ERRORED: {
            State.INITIALIZED,
            State.STARTED,
            State.FATAL,
        },
        State.FATAL: {
            State.INITIALIZED,
            State.STARTED,
            # Both `on_stopped()` and the run it was stopping failed.
            State.ERRORED,
            State.FATAL,
        },
    }

    def __init__(self):
        self.state = State.INITIALIZED
        self.error = None

    def __str__(self) -> str:
        return f"{self.state}: {self.error}" if self.error is not None else self.state

    def __repr__(self) -> str:
        return f"Status(state={self.state!r}, error={self.error!r})"

    def to_json(self):
        """Returns the state and the error as JSON-compatible data."""
        return {
            "state": str(self.state),
            "error": {
                "code": self.error.code,
                "message": self.error.message,
                "detail": copy.deepcopy(self.error.detail),
            }
            if isinstance(self.error, (RunnableRuntimeError, RunnableFatalError))
            else None,
        }

    def _transition_to_state(
        self,
        new_state: State,
        error: RunnableStatusError | None = None,
    ):
        if new_state not in self._valid_state_transitions[self.state]:
            raise AssertionError(
                f"Invalid status transition from current status '{self.state}' to new "
                f"status '{new_state}'.",
            )
        if new_state in (State.ERRORED, State.FATAL) and error is None:
            raise AssertionError(
                f"When transitioning to the '{new_state}' status, an error must be "
                f"provided.",
            )
        if new_state not in (State.ERRORED, State.FATAL) and error is not None:
            raise AssertionError(
                f"When transitioning to the '{new_state}' status, no error should be "
                f"provided.",
            )
        self.state = new_state
        self.error = error

    def _transition_to_initialized(self) -> None:
        self._transition_to_state(new_state=State.INITIALIZED)

    def _transition_to_started(self) -> None:
        self._transition_to_state(new_state=State.STARTED)

    def _transition_to_running(self) -> None:
        self._transition_to_state(new_state=State.RUNNING)

    def _transition_to_completed(self) -> None:
        self._transition_to_state(new_state=State.COMPLETED)

    def _transition_to_stopping(self) -> None:
        self._transition_to_state(new_state=State.STOPPING)

    def _transition_to_stopped(self) -> None:
        self._transition_to_state(new_state=State.STOPPED)

    def _transition_to_cancelled(self) -> None:
        self._transition_to_state(new_state=State.CANCELLED)

    def _transition_to_errored(self, error: RunnableRuntimeError) -> None:
        self._transition_to_state(new_state=State.ERRORED, error=error)

    def _transition_to_fatal(self, error: RunnableFatalError) -> None:
        self._transition_to_state(new_state=State.FATAL, error=error)
