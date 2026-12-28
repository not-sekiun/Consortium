import uuid
from dataclasses import dataclass

from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
    AgentCapabilityFatalError,
    AgentCapabilityLaunchError,
    AgentCapabilityTaskHandlerError,
)
from consortium.framework.objects.task_objects import TaskErrorRecord
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError as AgentCapabilityExecutionSignalError,
    AgentCapabilityLaunchError as AgentCapabilityLaunchSignalError,
)


# How a task ended: everything that is saved together when it does. `event_type` is None
# when the end adds no entry to the task's event log.
@dataclass(frozen=True, slots=True)
class TaskOutcome:
    state: TaskState
    error: TaskErrorRecord | None = None
    event_type: EventLogEntryType | None = None
    message: str | None = None
    data: dict[str, JsonValue] | None = None


def outcome_of_result(
    capability_name: str, result: Success | Failure | None
) -> TaskOutcome:
    if isinstance(result, Success):
        return TaskOutcome(
            state=TaskState.SUCCEEDED,
            event_type=EventLogEntryType.SUCCESS,
            message=result.message,
            data=result.data,
        )
    if isinstance(result, Failure):
        # The standard deliberate failure path, returned by on_execute to report a task
        # failure to the operator.
        return TaskOutcome(
            state=TaskState.FAILED,
            error=TaskErrorRecord.from_framework_error(
                error=AgentCapabilityExecutionError(
                    agent_capability_name=capability_name,
                    error_message=result.message,
                    detail=result.data,
                )
            ),
            event_type=EventLogEntryType.FAILURE,
            message=result.message,
            data=result.data,
        )
    # None: the capability reported everything through its event logger. Anything else it
    # should not have returned is treated the same, since it did complete.
    return TaskOutcome(state=TaskState.SUCCEEDED)


def outcome_of_error(capability_name: str, exc: Exception) -> TaskOutcome:
    if isinstance(exc, AgentCapabilityLaunchSignalError):
        return TaskOutcome(
            state=TaskState.ERRORED,
            error=TaskErrorRecord.from_framework_error(
                error=AgentCapabilityLaunchError(
                    agent_capability_name=capability_name,
                    error_message=exc.message,
                    detail=exc.detail,
                )
            ),
            event_type=EventLogEntryType.FAILURE,
            message=exc.message,
            data={"detail": exc.detail},
        )
    if isinstance(exc, AgentCapabilityExecutionSignalError):
        return TaskOutcome(
            state=TaskState.ERRORED,
            error=TaskErrorRecord.from_framework_error(
                error=AgentCapabilityExecutionError(
                    agent_capability_name=capability_name,
                    error_message=exc.message,
                    detail=exc.detail,
                )
            ),
            event_type=EventLogEntryType.FAILURE,
            message=exc.message,
            data={"detail": exc.detail},
        )
    # execute() classifies everything within the capability contract, so anything but its
    # fatal error escaped that classification and is a framework defect.
    error = (
        exc
        if isinstance(exc, AgentCapabilityFatalError)
        else AgentCapabilityTaskHandlerError(
            agent_capability_name=capability_name,
            underlying_exception=exc,
        )
    )
    return TaskOutcome(
        state=TaskState.ERRORED,
        error=TaskErrorRecord.from_framework_error(error=error),
        event_type=EventLogEntryType.ERROR,
        message=str(error),
        data=error.detail,
    )


def outcome_of_agent_removal(
    capability_name: str, agent_id: uuid.UUID, error_message: str
) -> TaskOutcome:
    return TaskOutcome(
        state=TaskState.ERRORED,
        error=TaskErrorRecord.from_framework_error(
            error=AgentCapabilityExecutionError(
                agent_capability_name=capability_name,
                error_message=error_message,
            )
        ),
        event_type=EventLogEntryType.ERROR,
        message=error_message,
        data={"agent_id": str(agent_id)},
    )


def outcome_of_server_shutdown(capability_name: str) -> TaskOutcome:
    error_message = "The server shut down before this task completed."
    return TaskOutcome(
        state=TaskState.ERRORED,
        error=TaskErrorRecord.from_framework_error(
            error=AgentCapabilityExecutionError(
                agent_capability_name=capability_name,
                error_message=error_message,
            )
        ),
        event_type=EventLogEntryType.ERROR,
        message=error_message,
    )


def outcome_of_cancellation() -> TaskOutcome:
    # A cancellation is a deliberate operator action rather than a failure, so it carries
    # no error. The warning-level entry marks that the task's work was abandoned.
    return TaskOutcome(
        state=TaskState.CANCELLED,
        event_type=EventLogEntryType.WARNING,
        message="The task was cancelled by an operator.",
    )
