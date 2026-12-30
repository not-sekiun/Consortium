"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`TasksServiceError`][consortium.framework.service_exceptions.tasks_service_exceptions.TasksServiceError]
        - [`TasksDatabaseError`][consortium.framework.service_exceptions.tasks_service_exceptions.TasksDatabaseError]
        - [`TaskNotFoundError`][consortium.framework.service_exceptions.tasks_service_exceptions.TaskNotFoundError]
        - [`TaskNotCancellableError`][consortium.framework.service_exceptions.tasks_service_exceptions.TaskNotCancellableError]
        - [`TaskNotDeletableError`][consortium.framework.service_exceptions.tasks_service_exceptions.TaskNotDeletableError]
        - [`TaskAlreadyFinishedError`][consortium.framework.service_exceptions.tasks_service_exceptions.TaskAlreadyFinishedError]
"""

from consortium.api.models.enums import TaskState
from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class TasksServiceError(BaseServiceError):
    """Base exception for all errors that occur within the tasks service."""

    code = "TASKS_SERVICE_ERROR"


class TasksDatabaseError(TasksServiceError):
    """Raised when a tasks database operation fails."""

    code = "TASKS_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str) -> None:
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class TaskNotFoundError(TasksServiceError):
    """Raised when a task is not found."""

    code = "TASK_NOT_FOUND_ERROR"

    def __init__(self, task_id: str) -> None:
        super().__init__(
            message=(
                "Failed to find the requested task. No task was found with the "
                f"provided task ID '{task_id}'."
            ),
        )


class TaskNotCancellableError(TasksServiceError):
    """Raised when task cancellation targets a task that has already finished."""

    code = "TASK_NOT_CANCELLABLE_ERROR"

    def __init__(self, task_str: str, state: TaskState) -> None:
        super().__init__(
            message=(
                f"Failed to cancel task {task_str}. Its current state is '{state}', "
                "and only a queued or running task can be cancelled."
            )
        )


class TaskNotDeletableError(TasksServiceError):
    """Raised when task deletion targets a task that has not finished."""

    code = "TASK_NOT_DELETABLE_ERROR"

    def __init__(self, task_str: str, state: TaskState) -> None:
        super().__init__(
            message=(
                f"Failed to delete task {task_str}. Its current state is '{state}', "
                "and only a finished task can be deleted."
            )
        )


class TaskAlreadyFinishedError(TasksServiceError):
    """Raised when an event log or progress mutation targets a finished task."""

    code = "TASK_ALREADY_FINISHED_ERROR"

    def __init__(self, task_id: str, state: TaskState) -> None:
        super().__init__(
            message=(
                f"Failed to modify task '{task_id}'. Its current state is '{state}', "
                "and only a queued or running task can be modified."
            )
        )
