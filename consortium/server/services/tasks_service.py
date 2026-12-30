import asyncio
import uuid
from collections.abc import Collection, Mapping
from typing import Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType, EventType, TaskState
from consortium.api.models.task_models import TaskSort
from consortium.framework._core.event_logging.event_log_records import (
    EventLogPage,
)
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.objects.task_objects import Task, TaskErrorRecord
from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.framework.service_exceptions.tasks_service_exceptions import (
    TaskAlreadyFinishedError,
    TaskNotDeletableError,
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.framework.services.tasks_service import (
    TasksServiceProtocol,
)
from consortium.server.database.tasks_database import (
    TaskCompletionResult,
    TasksDatabase,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseReferenceNotFoundError,
    DatabaseStateError,
)
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.events_service import EventsService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import (
    canonicalize_uuid,
    normalize_uuid,
    parse_uuid,
)

# How long to wait before each new attempt to save a log entry.
_APPEND_RETRY_DELAYS = (0.5, 1.0, 2.0)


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


class TasksService(TasksServiceProtocol):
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

    def create_event_logger(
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
        if limit is not None and limit < 1:
            raise InvalidPageError(parameter="limit", minimum=1)
        if offset is not None and offset < 0:
            raise InvalidPageError(parameter="offset", minimum=0)

        if agent_id is None:
            parsed_agent_id = None
        else:
            parsed_agent_id = parse_uuid(value=agent_id)
            if parsed_agent_id is None:
                self._logger.debug(
                    "Retrieved no tasks: agent ID filter {} is not a valid UUID",
                    agent_id,
                )
                return []

        parsed_ids = None
        if ids is not None:
            parsed_ids = [
                parsed_id
                for value in ids
                if (parsed_id := parse_uuid(value=value)) is not None
            ]

        try:
            tasks = await self._tasks_database.get_all(
                agent_id=parsed_agent_id,
                status=status,
                ids=parsed_ids,
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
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
    async def get(self, task_id: str | uuid.UUID) -> Task:
        task = await self.find(task_id=task_id)
        if task is None:
            normalized_task_id = canonicalize_uuid(value=task_id)
            raise TaskNotFoundError(
                task_id=normalized_task_id or normalize_uuid(value=task_id)
            )

        self._logger.debug("Retrieved task {}", task)
        return task

    @log_and_propagate_error_on_service_method
    async def get_with_event_log_page(
        self,
        task_id: str | uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage]:
        parsed_task_id = parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            result = await self._tasks_database.find_with_event_log_page(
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
        parsed_task_id = parse_uuid(value=task_id)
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
    async def delete(self, task_id: str | uuid.UUID) -> None:
        parsed_task_id = parse_uuid(value=task_id)
        if parsed_task_id is None:
            raise TaskNotFoundError(task_id=normalize_uuid(value=task_id))

        try:
            deletion = await self._tasks_database.delete(task_id=parsed_task_id)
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
            if self._channels_service.find(channel_id=channel["channel_id"]):
                self._channels_service.dispose(channel_id=channel["channel_id"])

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.TASK_DELETED,
                message=f"Deleted task: {deleted_task}",
                data=deleted_task.to_json(
                    event_log_page=deletion.deleted_event_log_page
                ),
            )
        )
        self._logger.debug("Deleted task {}", deleted_task)

    async def find(
        self,
        task_id: str | uuid.UUID,
        agent_id: str | uuid.UUID | None = None,
        status: TaskState | None = None,
    ) -> Task | None:
        parsed_task_id = parse_uuid(value=task_id)
        if parsed_task_id is None:
            return None

        parsed_agent_id: uuid.UUID | None = None
        if agent_id is not None:
            parsed_agent_id = parse_uuid(value=agent_id)
            if parsed_agent_id is None:
                return None

        try:
            return await self._tasks_database.find(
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
    async def create(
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
            task = await self._tasks_database.create(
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
    async def mark_running(self, task_id: uuid.UUID) -> Task | None:
        try:
            return await self._tasks_database.mark_running(task_id=task_id)
        except BaseDatabaseError as exc:
            raise TasksDatabaseError(
                operation="mark the task as running",
                underlying_error=exc.message,
            ) from exc

    # Records how a task ended, whichever way: `state` is any final state, not only
    # success. Returns `None` if the task had already ended or was deleted.
    @log_and_propagate_error_on_service_method
    async def complete(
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
            return await self._tasks_database.complete(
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
    async def recover_interrupted(self) -> list[Task]:
        """Marks leftover QUEUED/RUNNING tasks as ERRORED after a server restart."""
        try:
            recovered = await self._tasks_database.recover_interrupted()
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
