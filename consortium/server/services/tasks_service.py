import asyncio
import uuid
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType, EventType, TaskState
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.server.database.tasks_database import (
    TaskCompletionResult,
    TasksDatabase,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseReferenceNotFoundError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotDeletableError,
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.task_objects import Task, TaskErrorRecord
from consortium.server.services.events_service import EventsService
from consortium.server.services.task_runtime_service import TaskRuntimeService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid

if TYPE_CHECKING:
    from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
    from consortium.server.objects.agent_objects import Agent


def _parse_uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    canonical = canonicalize_uuid(value=value)
    if canonical is None:
        return None
    return uuid.UUID(canonical)


class SqlTaskEventLogStore:
    """SQL-backed `EventLogStore` bound to one task's ID and `TasksDatabase`."""

    def __init__(
        self,
        task_id: uuid.UUID,
        tasks_database: TasksDatabase,
    ) -> None:
        self._task_id = task_id
        self._tasks_database = tasks_database

    @property
    def subject_id(self) -> uuid.UUID:
        return self._task_id

    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> EventLogEntry:
        try:
            return await self._tasks_database.append_event_log_entry(
                task_id=self._task_id,
                event_type=event_type,
                message=message,
                data=data,
            )
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="append a task event log entry",
                underlying_error=exc.message,
            ) from exc

    async def update_progress(
        self,
        percent_complete: float = 0.0,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> CurrentProgress:
        try:
            return await self._tasks_database.update_progress(
                task_id=self._task_id,
                percent_complete=percent_complete,
                message=message,
                data=data,
            )
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="update task progress",
                underlying_error=exc.message,
            ) from exc

    async def clear_progress(self) -> None:
        try:
            await self._tasks_database.clear_progress(task_id=self._task_id)
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="clear task progress",
                underlying_error=exc.message,
            ) from exc

    async def read_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        try:
            return await self._tasks_database.read_event_log_page(
                task_id=self._task_id,
                limit=limit,
                offset=offset,
                include_entries=include_entries,
            )
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="read the task event log",
                underlying_error=exc.message,
            ) from exc


class TasksService:
    def __init__(
        self,
        events_service: EventsService,
        task_runtime_service: TaskRuntimeService,
        tasks_database: TasksDatabase,
    ) -> None:
        self._events_service = events_service
        self._task_runtime_service = task_runtime_service
        self._tasks_database = tasks_database
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "TasksService"

    def __repr__(self) -> str:
        return "TasksService()"

    def create_event_logger_for_task(
        self,
        task_id: uuid.UUID,
        system_logger: Any = None,
    ) -> EventLogger:
        """Builds an `EventLogger` backed by this service's SQL task store."""
        return EventLogger(
            store=SqlTaskEventLogStore(
                task_id=task_id,
                tasks_database=self._tasks_database,
            ),
            system_logger=system_logger,
        )

    @log_and_propagate_error_on_service_method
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
        if agent_id is None:
            parsed_agent_id = None
        else:
            parsed_agent_id = _parse_uuid(value=agent_id)
            if parsed_agent_id is None:
                self._logger.debug(
                    "Retrieved no tasks: agent ID filter {} is not a valid UUID",
                    agent_id,
                )
                return []

        try:
            tasks = await self._tasks_database.get_all_tasks(
                agent_id=parsed_agent_id,
                status=status,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="retrieve tasks",
                underlying_error=exc.message,
            ) from exc

        self._logger.debug(
            "Retrieved tasks with agent ID {} and status {} ({} retrieved)",
            parsed_agent_id,
            status,
            len(tasks),
        )
        return tasks

    @log_and_propagate_error_on_service_method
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
        task = await self.find_task(task_id=task_id)
        if task is None:
            normalized_task_id = canonicalize_uuid(value=task_id)
            raise TaskNotFoundError(
                task_id=normalized_task_id or normalize_uuid(value=task_id)
            )

        self._logger.debug("Retrieved task {}", task)
        return task

    @log_and_propagate_error_on_service_method
    async def get_task_with_event_log_page(
        self,
        task_id: str | uuid.UUID,
        *,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage]:
        """Returns a task snapshot together with a page of its event log entries."""
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            result = await self._tasks_database.get_task_with_event_log_page(
                task_id=parsed_task_id,
                limit=limit,
                offset=offset,
                include_entries=include_entries,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="retrieve the task",
                underlying_error=exc.message,
            ) from exc

        if result is None:
            raise TaskNotFoundError(task_id=str(parsed_task_id))

        task, page = result
        self._logger.debug("Retrieved task {} with event log page", task)
        return task, page

    @log_and_propagate_error_on_service_method
    async def read_event_log_page(
        self,
        task_id: str | uuid.UUID,
        *,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        """Reads a page of event log entries for a task."""
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            return await self._tasks_database.read_event_log_page(
                task_id=parsed_task_id,
                limit=limit,
                offset=offset,
                include_entries=include_entries,
            )
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(parsed_task_id)) from exc
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="read the task event log",
                underlying_error=exc.message,
            ) from exc

    @staticmethod
    async def _shutdown_queues(queues: list[TaskMessagesQueue]) -> None:
        # Immediate shutdown drops buffered messages and wakes readers already blocked
        # in get() so they observe end of stream instead of deleted task output.
        for queue in queues:
            await queue.shutdown(immediate=True)

    async def _finalize_task_deletion(
        self,
        *,
        parsed_task_id: uuid.UUID,
        deleted_task: Task,
    ) -> None:
        # Pop and detach runtime synchronously before any await so a subsequent
        # cancellation cannot leave a dangling handler or skip TASK_DELETED.
        runtime = self._task_runtime_service.pop(task_id=parsed_task_id)
        queues = runtime.detach() if runtime is not None else []

        # Emit TASK_DELETED only after the DELETE ... RETURNING transaction committed,
        # carrying the authoritative deleted snapshot (task fields + total_count).
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.TASK_DELETED,
                message=f"Deleted task: {deleted_task}",
                data=deleted_task.to_json(),
            )
        )
        self._logger.debug("Deleted task {}", deleted_task)

        if queues:
            await self._shutdown_queues(queues=queues)

    @log_and_propagate_error_on_service_method
    async def delete_task_by_task_id(self, task_id: str | uuid.UUID) -> None:
        """Deletes a task that is not RUNNING and tears down its runtime state.

        Args:
            task_id: The ID of the task to delete.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TaskNotDeletableError: If the task is currently RUNNING.
            TasksDatabaseError: If deleting the task in the database fails.
        """
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        # Run the SQL DELETE in a shielded task so that if the caller is cancelled
        # while SQLAlchemy is finishing its shielded commit, we still observe the
        # committed deletion and run runtime teardown + TASK_DELETED in the background.
        delete_task = asyncio.create_task(
            self._tasks_database.delete_task_by_task_id(task_id=parsed_task_id)
        )
        try:
            deletion = await asyncio.shield(delete_task)
        except asyncio.CancelledError:

            async def _reconcile_cancelled_delete() -> None:
                try:
                    committed = await delete_task
                except BaseException:
                    return
                if committed.deleted_task is not None:
                    await self._finalize_task_deletion(
                        parsed_task_id=parsed_task_id,
                        deleted_task=committed.deleted_task,
                    )

            run_async_background_task(coroutine=_reconcile_cancelled_delete())
            raise
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="delete the task",
                underlying_error=exc.message,
            ) from exc

        if deletion.deleted_task is None:
            if deletion.existing_task is not None:
                raise TaskNotDeletableError(
                    task_str=str(deletion.existing_task),
                    state=deletion.existing_task.state,
                )
            raise TaskNotFoundError(task_id=str(parsed_task_id))

        await self._finalize_task_deletion(
            parsed_task_id=parsed_task_id,
            deleted_task=deletion.deleted_task,
        )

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
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            return None

        parsed_agent_id: uuid.UUID | None = None
        if agent_id is not None:
            parsed_agent_id = _parse_uuid(value=agent_id)
            if parsed_agent_id is None:
                return None

        try:
            return await self._tasks_database.get_task_by_task_id(
                task_id=parsed_task_id,
                agent_id=parsed_agent_id,
                status=status,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="retrieve the task",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def _create_task(
        self,
        *,
        agent_id: uuid.UUID,
        command: str,
        arguments: Mapping[str, JsonValue],
        task_id: uuid.UUID | None = None,
    ) -> Task:
        # Internal: called by Agent.submit_task after argument validation.
        try:
            task = await self._tasks_database.create_task(
                task_id=task_id,
                agent_id=agent_id,
                command=command,
                arguments=arguments,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="create the task",
                underlying_error=exc.message,
            ) from exc

        self._logger.debug("Created task {} for agent {}", task, agent_id)
        return task

    @log_and_propagate_error_on_service_method
    async def _mark_task_running(self, task_id: uuid.UUID) -> Task | None:
        try:
            return await self._tasks_database.mark_running(task_id=task_id)
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="mark the task as running",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def _complete_task(
        self,
        task_id: uuid.UUID,
        *,
        state: TaskState,
        error: TaskErrorRecord | None = None,
        event_type: EventLogEntryType | None = None,
        entry_message: str | None = None,
        entry_data: Mapping[str, JsonValue] | None = None,
    ) -> TaskCompletionResult | None:
        try:
            return await self._tasks_database.complete_task(
                task_id=task_id,
                state=state,
                error=error,
                event_type=event_type,
                entry_message=entry_message,
                entry_data=entry_data,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="complete the task",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def _error_pending_tasks_for_agent(
        self,
        agent: Agent,
        error_message: str,
    ) -> list[Task]:
        # Internal: called by AgentsService when an agent is removed and exposed to
        # callers only through Agent.error_pending_tasks.
        # Pop and detach every runtime synchronously before the first await so no
        # running handler can keep executing or keep the removed agent alive while SQL
        # runs.
        runtimes = self._task_runtime_service.pop_all_for_agent(agent_id=agent.agent_id)
        queues_to_shut_down = [
            queue for runtime in runtimes for queue in runtime.detach()
        ]

        try:
            try:
                errored_tasks = await self._tasks_database.error_tasks_for_agent(
                    agent_id=agent.agent_id,
                    error_message=error_message,
                )
            except BaseDatabaseError as exc:
                raise TasksDatabaseError(
                    operation="error pending tasks for the agent",
                    underlying_error=exc.message,
                ) from exc
        finally:
            if queues_to_shut_down:
                await self._shutdown_queues(queues=queues_to_shut_down)

        self._logger.debug(
            "Marked {} pending task(s) as ERRORED because agent {} was removed",
            len(errored_tasks),
            agent,
        )
        return errored_tasks

    @log_and_propagate_error_on_service_method
    async def recover_interrupted_tasks(self) -> list[Task]:
        """Marks leftover QUEUED/RUNNING tasks as ERRORED after a server restart."""
        try:
            recovered = await self._tasks_database.recover_interrupted_tasks()
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="recover interrupted tasks",
                underlying_error=exc.message,
            ) from exc
        if recovered:
            self._logger.info(
                "Recovered {} interrupted task(s) from a previous server run",
                len(recovered),
            )
        return recovered
