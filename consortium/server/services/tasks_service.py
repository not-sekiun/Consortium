import asyncio
import uuid
from collections.abc import Mapping
from typing import Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType, EventType, TaskState
from consortium.framework._core.event_logging.event_log_records import (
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
    DatabaseStateError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskAlreadyFinishedError,
    TaskNotDeletableError,
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.task_objects import Task, TaskErrorRecord
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid

# How long to wait before each new attempt to save a log entry.
_APPEND_RETRY_DELAYS = (0.5, 1.0, 2.0)


def _parse_uuid(value: str | uuid.UUID) -> uuid.UUID | None:
    canonical = canonicalize_uuid(value=value)
    if canonical is None:
        return None
    return uuid.UUID(canonical)


# A capability only reports through its log, so a database that is briefly unavailable must
# not fail the task: what cannot be saved is dropped and noted in the server's log.
class SqlTaskEventLogStore:
    """SQL-backed `EventLogStore` bound to one task's ID and `TasksDatabase`."""

    def __init__(
        self,
        task_id: uuid.UUID,
        tasks_database: TasksDatabase,
        logger: Any,
    ) -> None:
        self._task_id = task_id
        self._tasks_database = tasks_database
        self._logger = logger

    @property
    def subject_id(self) -> uuid.UUID:
        return self._task_id

    def _convert_state_error(self, exc: DatabaseStateError) -> TaskAlreadyFinishedError:
        assert exc.detail is not None and isinstance(exc.detail["state"], str)
        return TaskAlreadyFinishedError(
            task_id=str(self._task_id),
            state=TaskState(exc.detail["state"]),
        )

    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> None:
        for delay in (*_APPEND_RETRY_DELAYS, None):
            try:
                await self._tasks_database.append_event_log_entry(
                    task_id=self._task_id,
                    event_type=event_type,
                    message=message,
                    data=data,
                )
                return
            except DatabaseReferenceNotFoundError as exc:
                raise TaskNotFoundError(task_id=str(self._task_id)) from exc
            except DatabaseStateError as exc:
                raise self._convert_state_error(exc=exc) from exc
            except BaseDatabaseError as exc:
                if delay is None:
                    self._logger.error(
                        "Dropped a log entry of task {}. {}", self._task_id, exc
                    )
                    return
                await asyncio.sleep(delay)

    async def update_progress(
        self,
        message: str | None = None,
        percent_complete: float = 0.0,
        data: Mapping[str, JsonValue] | None = None,
    ) -> None:
        try:
            await self._tasks_database.update_progress(
                task_id=self._task_id,
                message=message,
                percent_complete=percent_complete,
                data=data,
            )
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except DatabaseStateError as exc:
            raise self._convert_state_error(exc=exc) from exc
        except BaseDatabaseError as exc:
            self._logger.warning(
                "Skipped a progress update of task {}. {}", self._task_id, exc
            )

    async def clear_progress(self) -> None:
        try:
            await self._tasks_database.clear_progress(task_id=self._task_id)
        except DatabaseReferenceNotFoundError as exc:
            raise TaskNotFoundError(task_id=str(self._task_id)) from exc
        except DatabaseStateError as exc:
            raise self._convert_state_error(exc=exc) from exc
        except BaseDatabaseError as exc:
            self._logger.warning(
                "Could not clear the progress of task {}. {}", self._task_id, exc
            )

    async def read_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        try:
            return await self._tasks_database.get_event_log_page(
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
        tasks_database: TasksDatabase,
        channels_service: ChannelsService,
    ) -> None:
        self._events_service = events_service
        self._tasks_database = tasks_database
        self._channels_service = channels_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "Tasks Service"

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
                logger=self._logger,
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
    async def get_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        """Returns a page of event log entries for a task."""
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            return await self._tasks_database.get_event_log_page(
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

    @log_and_propagate_error_on_service_method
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
        parsed_task_id = _parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            deletion = await self._tasks_database.delete_task_by_task_id(
                task_id=parsed_task_id
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="delete the task",
                underlying_error=exc.message,
            ) from exc

        deleted_task = deletion.deleted_task
        if deleted_task is None:
            if deletion.existing_task is not None:
                raise TaskNotDeletableError(
                    task_str=str(deletion.existing_task),
                    state=deletion.existing_task.state,
                )
            raise TaskNotFoundError(task_id=str(parsed_task_id))

        for channel in deleted_task.channels.values():
            # Already gone if the client could only send on it, or if the task is from
            # before the server restarted.
            if self._channels_service.find_channel(channel_id=channel["channel_id"]):
                self._channels_service.dispose(channel_id=channel["channel_id"])

        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.TASK_DELETED,
                message=f"Deleted task: {deleted_task}",
                data=deleted_task.to_json(
                    event_log_page=deletion.deleted_event_log_page
                ),
            )
        )
        self._logger.debug("Deleted task {}", deleted_task)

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
        agent_id: uuid.UUID,
        command: str,
        arguments: Mapping[str, JsonValue],
        channels: Mapping[str, dict[str, str]],
        task_id: uuid.UUID | None = None,
    ) -> Task:
        # Internal, like the two transitions below: only a TaskExecution creates and
        # finishes tasks.
        try:
            task = await self._tasks_database.create_task(
                agent_id=agent_id,
                command=command,
                arguments=arguments,
                channels=channels,
                task_id=task_id,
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
        state: TaskState,
        error: TaskErrorRecord | None = None,
        event_type: EventLogEntryType | None = None,
        entry_message: str | None = None,
        entry_data: Mapping[str, JsonValue] | None = None,
        clear_started: bool = False,
    ) -> TaskCompletionResult | None:
        try:
            return await self._tasks_database.complete_task(
                task_id=task_id,
                state=state,
                error=error,
                event_type=event_type,
                entry_message=entry_message,
                entry_data=entry_data,
                clear_started=clear_started,
            )
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="complete the task",
                underlying_error=exc.message,
            ) from exc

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
