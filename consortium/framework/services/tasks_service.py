import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import TaskState

if TYPE_CHECKING:
    from consortium.framework._core.event_logging.event_log_records import EventLogPage
    from consortium.framework.objects.task_objects import Task


class TasksServiceProtocol(Protocol):
    """Gives access to the tasks of every agent."""

    @abstractmethod
    async def get_all_tasks(
        self,
        agent_id: str | uuid.UUID | None = None,
        status: TaskState | None = None,
    ) -> list[Task]:
        """Returns global task records filtered by owner and/or state.

        Args:
            agent_id: The ID of the agent whose tasks to return. When `None`, tasks
                are not filtered by owner. A value that is not a valid UUID matches
                no tasks.
            status: The task state to filter by. When `None`, tasks are not
                filtered by state.

        Returns:
            The matching immutable task snapshots. Empty if none match, or if
            `agent_id` is not a valid UUID.

        Raises:
            TasksDatabaseError: If querying the tasks database fails.
        """

    @abstractmethod
    async def get_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        """Returns a global task snapshot by its ID.

        Args:
            task_id: The ID of the task to retrieve.

        Returns:
            The requested task snapshot.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TasksDatabaseError: If querying the tasks database fails.
        """

    @abstractmethod
    async def get_task_with_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage]:
        """Returns a task snapshot together with a page of its event log entries."""

    @abstractmethod
    async def get_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        """Returns a page of event log entries for a task."""

    @abstractmethod
    async def delete_task_by_task_id(self, task_id: str | uuid.UUID) -> None:
        """Deletes a finished task and emits a `TASK_DELETED` event.

        The channels that are still open for the task are disposed.

        Args:
            task_id: The ID of the task to delete.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TaskNotDeletableError: If the task is still QUEUED or RUNNING.
            TasksDatabaseError: If deleting the task in the database fails.
        """

    @abstractmethod
    async def find_task(
        self,
        task_id: str | uuid.UUID,
        agent_id: str | uuid.UUID | None = None,
        status: TaskState | None = None,
    ) -> Task | None:
        """Find a task by ID, optionally scoped to an owner and state.

        Args:
            task_id: The ID of the task to find.
            agent_id: When provided, the task is only returned if it is owned by
                this agent ID.
            status: When provided, the task is only returned if it is in this
                state.

        Returns:
            The matching task snapshot, or `None` if `task_id` is not a valid UUID,
            no task with that ID exists, or the task does not match the given
            `agent_id` or `status`.

        Raises:
            TasksDatabaseError: If querying the tasks database fails.
        """
