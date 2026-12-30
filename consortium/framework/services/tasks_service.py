import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import TaskState

if TYPE_CHECKING:
    from consortium.api.models.task_models import TaskSort
    from consortium.framework._core.event_logging.event_log_records import EventLogPage
    from consortium.framework.objects.task_objects import Task


class TasksServiceProtocol(Protocol):
    """Gives access to the tasks of every agent."""

    @abstractmethod
    async def get_all(
        self,
        agent_id: str | uuid.UUID | None = None,
        status: TaskState | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: TaskSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Task]:
        """Returns the tasks that match every filter, sorted and then paged.

        Without arguments, every task is returned, oldest first.

        Args:
            agent_id: Only tasks of this agent. A value that is not a valid UUID matches
                no tasks.
            status: Only tasks in this state.
            ids: Only tasks with these IDs. An empty collection matches no tasks. IDs
                that no task has, and values that are not valid UUIDs, are left out.
            id_prefix: Only tasks whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no tasks.
            search: Only tasks whose command contains this text, ignoring case. No
                character is a wildcard.
            sort: The field to sort by, or `-field` for descending. Tasks with the same
                value are ordered by ID.
            limit: The most tasks to return. When `None`, all matching tasks are
                returned.
            offset: How many matching tasks to skip, in the order of `sort`. Tasks
                created or deleted between two calls can shift a page.

        Returns:
            The matching immutable task snapshots. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            TasksDatabaseError: If querying the tasks database fails.
        """

    @abstractmethod
    async def get(self, task_id: str | uuid.UUID) -> Task:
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
    async def get_with_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage]:
        """Returns a task snapshot together with a page of its event log entries.

        Args:
            task_id: The ID of the task.
            limit: The most entries to return.
            offset: The position of the first entry to return, counted from the oldest.
                A negative one counts back from the newest. When `None`, the newest
                entries are returned.
            include_entries: When `False`, the page has no entries, only the progress
                and the total count.

        Returns:
            The task snapshot and the page, whose entries are ordered oldest first.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TasksDatabaseError: If querying the tasks database fails.
        """

    @abstractmethod
    async def get_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        """Returns a page of event log entries for a task.

        Args:
            task_id: The ID of the task.
            limit: The most entries to return.
            offset: The position of the first entry to return, counted from the oldest.
                A negative one counts back from the newest. When `None`, the newest
                entries are returned.
            include_entries: When `False`, the page has no entries, only the progress
                and the total count.

        Returns:
            The page, whose entries are ordered oldest first.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TasksDatabaseError: If querying the tasks database fails.
        """

    @abstractmethod
    async def delete(self, task_id: str | uuid.UUID) -> None:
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
    async def find(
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
