import copy
import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NoReturn

from pydantic import JsonValue
from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.utils import utc_now
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
)
from consortium.server.database.database_models import (
    TaskDBModel,
    TaskEventLogEntryDBModel,
)
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseReferenceNotFoundError,
    DatabaseStateError,
)
from consortium.server.objects.task_objects import Task, TaskErrorRecord

_PENDING_TASK_STATES = (TaskState.QUEUED, TaskState.RUNNING)
_TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.ERRORED,
        TaskState.CANCELLED,
    }
)
DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE = "Task interrupted by server restart."


@dataclass(frozen=True, slots=True)
class TaskCompletionResult:
    """Authoritative outcome of an atomic `complete_task` transition."""

    task: Task
    previous_state: TaskState
    entry: EventLogEntry | None = None


@dataclass(frozen=True, slots=True)
class TaskDeletionResult:
    """Outcome of deleting a task if it has finished.

    Exactly one of three shapes is returned:
    - `deleted_task` is set (`existing_task` is `None`): the task was deleted.
    - `existing_task` is set (`deleted_task` is `None`): the task exists but has not
      finished, so it could not be deleted.
    - Both are `None`: no task with the given ID exists.
    """

    deleted_task: Task | None
    existing_task: Task | None
    # The last entries of the deleted task's event log, which are gone with it.
    deleted_event_log_page: EventLogPage | None


def _require_json_serializable(value: Any) -> None:
    # Fail before opening a transaction so non-serializable caller payloads propagate
    # as caller defects (TypeError / ValueError for NaN/Inf) rather than database errors.
    json.dumps(value, allow_nan=False)


def _normalize_utc(value: datetime) -> datetime:
    # Normalize timezone-aware instants to UTC; leave naive values for UTCDateTime to
    # reject so naive inputs fail consistently across all database models.
    return value.astimezone(UTC) if value.tzinfo is not None else value


def _default_error_factory(error_message: str) -> Callable[[str], TaskErrorRecord]:
    def _build(command: str) -> TaskErrorRecord:
        return TaskErrorRecord.from_framework_error(
            error=AgentCapabilityExecutionError(
                agent_capability_name=command,
                error_message=error_message,
            )
        )

    return _build


async def _raise_missing_or_finished(
    session: AsyncSession, task_id: uuid.UUID
) -> NoReturn:
    existing_state = await session.scalar(
        select(TaskDBModel.state).where(TaskDBModel.task_id == task_id)
    )
    if existing_state is None:
        raise DatabaseReferenceNotFoundError(message=f"No task has the ID '{task_id}'.")
    raise DatabaseStateError(
        message=f"Task '{task_id}' is already finished with state '{existing_state}'.",
        detail={"state": existing_state.value},
    )


async def _read_page_for_task_row(
    session: AsyncSession,
    task_row: TaskDBModel,
    limit: int = 10,
    offset: int | None = None,
    include_entries: bool = True,
) -> EventLogPage:
    total_count = task_row.last_sequence + 1
    current_progress = (
        CurrentProgress(
            percent_complete=task_row.current_progress.percent_complete,
            message=task_row.current_progress.message,
            data=copy.deepcopy(task_row.current_progress.data),
            datetime_reported=task_row.current_progress.datetime_reported,
        )
        if task_row.current_progress is not None
        else None
    )

    if not include_entries or limit <= 0 or total_count <= 0:
        return EventLogPage(
            current_progress=current_progress,
            total_count=total_count,
            entries=(),
        )

    max_seq = task_row.last_sequence
    if offset is None:
        start_seq = max(0, max_seq - limit + 1)
        end_seq = max_seq
    elif offset < 0:
        start_seq = max(0, max_seq + offset + 1)
        end_seq = min(start_seq + limit - 1, max_seq)
    else:
        start_seq = offset
        end_seq = min(offset + limit - 1, max_seq)

    if start_seq > end_seq:
        return EventLogPage(
            current_progress=current_progress,
            total_count=total_count,
            entries=(),
        )

    entry_rows = (
        await session.scalars(
            select(TaskEventLogEntryDBModel)
            .where(
                TaskEventLogEntryDBModel.task_id == task_row.task_id,
                TaskEventLogEntryDBModel.sequence >= start_seq,
                TaskEventLogEntryDBModel.sequence <= end_seq,
            )
            .order_by(TaskEventLogEntryDBModel.sequence)
        )
    ).all()

    if not entry_rows:
        # Sequences are contiguous 0..last_sequence, so an empty result for an
        # in-range slice indicates the task was deleted between the header SELECT
        # and the entries SELECT. Re-verify the header row directly in SQL (bypassing
        # the ORM identity map) rather than returning total_count > 0 with no entries.
        still_present = await session.scalar(
            select(TaskDBModel.task_id).where(TaskDBModel.task_id == task_row.task_id)
        )
        if still_present is None:
            raise DatabaseReferenceNotFoundError(
                message=f"No task has the ID '{task_row.task_id}'."
            )

    return EventLogPage(
        current_progress=current_progress,
        total_count=total_count,
        entries=tuple(row.to_event_log_entry() for row in entry_rows),
    )


class TasksDatabase(BaseDatabase):
    """SQL persistence port for task records and their event logs.

    Every write operation starts with a conditional write statement (`INSERT`,
    `UPDATE ... RETURNING`, or `DELETE ... RETURNING`) so SQLite WAL acquires the
    write lock immediately without read-to-write upgrade deadlocks, and PostgreSQL
    `READ COMMITTED` serializes concurrent mutations under the task row lock.
    """

    async def create_task(
        self,
        agent_id: uuid.UUID,
        command: str,
        arguments: Mapping[str, JsonValue],
        task_id: uuid.UUID | None = None,
        datetime_created: datetime | None = None,
    ) -> Task:
        arguments_copy = copy.deepcopy(dict(arguments))
        _require_json_serializable(arguments_copy)
        created_at = _normalize_utc(
            datetime_created if datetime_created is not None else utc_now()
        )
        async with self._session(action="create the task") as session:
            row = TaskDBModel(
                task_id=task_id if task_id is not None else uuid.uuid4(),
                agent_id=agent_id,
                command=command,
                arguments=arguments_copy,
                state=TaskState.QUEUED,
                error=None,
                current_progress=None,
                last_sequence=-1,
                datetime_created=created_at,
                datetime_started=None,
                datetime_completed=None,
            )
            session.add(row)
            await session.flush()
            return row.to_domain_model()

    async def get_task_by_task_id(
        self,
        task_id: uuid.UUID,
        agent_id: uuid.UUID | None = None,
        status: TaskState | None = None,
    ) -> Task | None:
        statement = select(TaskDBModel).where(TaskDBModel.task_id == task_id)
        if agent_id is not None:
            statement = statement.where(TaskDBModel.agent_id == agent_id)
        if status is not None:
            statement = statement.where(TaskDBModel.state == status)

        async with self._session(action="get the task by ID") as session:
            row = (await session.scalars(statement)).one_or_none()
            return row.to_domain_model() if row is not None else None

    async def get_task_with_event_log_page(
        self,
        task_id: uuid.UUID,
        agent_id: uuid.UUID | None = None,
        status: TaskState | None = None,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage] | None:
        statement = select(TaskDBModel).where(TaskDBModel.task_id == task_id)
        if agent_id is not None:
            statement = statement.where(TaskDBModel.agent_id == agent_id)
        if status is not None:
            statement = statement.where(TaskDBModel.state == status)

        async with self._session(action="get the task and event log page") as session:
            row = (await session.scalars(statement)).one_or_none()
            if row is None:
                return None
            task_snapshot = row.to_domain_model()
            try:
                page = await _read_page_for_task_row(
                    session=session,
                    task_row=row,
                    limit=limit,
                    offset=offset,
                    include_entries=include_entries,
                )
            except DatabaseReferenceNotFoundError:
                return None
            return task_snapshot, page

    async def get_all_tasks(
        self,
        agent_id: uuid.UUID | None = None,
        status: TaskState | None = None,
    ) -> list[Task]:
        statement = select(TaskDBModel)
        if agent_id is not None:
            statement = statement.where(TaskDBModel.agent_id == agent_id)
        if status is not None:
            statement = statement.where(TaskDBModel.state == status)
        statement = statement.order_by(
            TaskDBModel.datetime_created,
            TaskDBModel.task_id,
        )

        async with self._session(action="get all tasks") as session:
            rows = (await session.scalars(statement)).all()
            return [row.to_domain_model() for row in rows]

    async def mark_running(
        self,
        task_id: uuid.UUID,
        datetime_started: datetime | None = None,
    ) -> Task | None:
        started_at = _normalize_utc(
            datetime_started if datetime_started is not None else utc_now()
        )
        async with self._session(action="mark the task as running") as session:
            row = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state == TaskState.QUEUED,
                    )
                    .values(
                        state=TaskState.RUNNING,
                        datetime_started=started_at,
                    )
                    .returning(TaskDBModel)
                )
            ).one_or_none()
            return row.to_domain_model() if row is not None else None

    async def complete_task(
        self,
        task_id: uuid.UUID,
        state: TaskState,
        error: TaskErrorRecord | None = None,
        event_type: EventLogEntryType | None = None,
        entry_message: str | None = None,
        entry_data: Mapping[str, JsonValue] | None = None,
        datetime_completed: datetime | None = None,
        entry_datetime_reported: datetime | None = None,
        clear_started: bool = False,
    ) -> TaskCompletionResult | None:
        if state not in _TERMINAL_TASK_STATES:
            raise ValueError(
                f"complete_task requires a terminal TaskState, got {state!r}."
            )
        if state in (TaskState.FAILED, TaskState.ERRORED) and error is None:
            raise ValueError(
                f"Transitioning a task to '{state}' requires an error record."
            )
        if state in (TaskState.SUCCEEDED, TaskState.CANCELLED) and error is not None:
            raise ValueError(f"Transitioning a task to '{state}' forbids an error.")
        if event_type is None and (entry_message is not None or entry_data is not None):
            raise ValueError(
                "entry_message and entry_data require event_type to be provided."
            )
        if entry_message is not None and not isinstance(entry_message, str):
            raise TypeError(
                f"entry_message must be a string or None, got {type(entry_message).__name__}."
            )

        error_snapshot: TaskErrorRecord | None = None
        if error is not None:
            if not isinstance(error.code, str):
                raise TypeError(
                    f"error.code must be a string, got {type(error.code).__name__}."
                )
            if not isinstance(error.message, str):
                raise TypeError(
                    f"error.message must be a string, got {type(error.message).__name__}."
                )
            detail_copy = (
                copy.deepcopy(error.detail) if error.detail is not None else None
            )
            if detail_copy is not None:
                _require_json_serializable(detail_copy)
            error_snapshot = TaskErrorRecord(
                code=error.code,
                message=error.message,
                detail=detail_copy,
            )

        entry_payload: dict[str, JsonValue] | None = None
        if event_type is not None:
            entry_payload = (
                copy.deepcopy(dict(entry_data)) if entry_data is not None else {}
            )
            _require_json_serializable(entry_payload)

        completed_at = _normalize_utc(
            datetime_completed if datetime_completed is not None else utc_now()
        )
        reported_at = _normalize_utc(
            entry_datetime_reported
            if entry_datetime_reported is not None
            else completed_at
        )

        update_values: dict[str, Any] = {
            "state": state,
            "error": error_snapshot,
            "datetime_completed": completed_at,
        }
        if clear_started:
            update_values["datetime_started"] = None
        if event_type is not None:
            update_values["last_sequence"] = TaskDBModel.last_sequence + 1

        async with self._session(action="complete the task") as session:
            updated_row = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state.in_(_PENDING_TASK_STATES),
                    )
                    .values(**update_values)
                    .returning(TaskDBModel)
                )
            ).one_or_none()
            if updated_row is None:
                return None

            previous_state = (
                TaskState.QUEUED
                if clear_started or updated_row.datetime_started is None
                else TaskState.RUNNING
            )

            entry: EventLogEntry | None = None
            if event_type is not None:
                assert entry_payload is not None
                entry_row = TaskEventLogEntryDBModel(
                    task_id=task_id,
                    sequence=updated_row.last_sequence,
                    event_type=event_type,
                    message=entry_message,
                    data=entry_payload,
                    datetime_reported=reported_at,
                )
                session.add(entry_row)
                await session.flush()
                entry = entry_row.to_event_log_entry()

            return TaskCompletionResult(
                task=updated_row.to_domain_model(),
                previous_state=previous_state,
                entry=entry,
            )

    async def recover_interrupted_tasks(
        self,
        error_message: str = DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
        error_factory: Callable[[str], TaskErrorRecord] | None = None,
        entry_data: Mapping[str, JsonValue] | None = None,
        datetime_completed: datetime | None = None,
    ) -> list[Task]:
        payload = copy.deepcopy(dict(entry_data)) if entry_data is not None else {}
        _require_json_serializable(payload)
        completed_at = _normalize_utc(
            datetime_completed if datetime_completed is not None else utc_now()
        )
        factory = (
            error_factory
            if error_factory is not None
            else _default_error_factory(error_message=error_message)
        )

        async with self._session(action="recover interrupted tasks") as session:
            updated_rows = list(
                (
                    await session.scalars(
                        update(TaskDBModel)
                        .where(TaskDBModel.state.in_(_PENDING_TASK_STATES))
                        .values(
                            state=TaskState.ERRORED,
                            datetime_completed=completed_at,
                            last_sequence=TaskDBModel.last_sequence + 1,
                        )
                        .returning(TaskDBModel)
                    )
                ).all()
            )
            if not updated_rows:
                return []

            error_updates: list[dict[str, Any]] = []
            entry_inserts: list[dict[str, Any]] = []
            records: list[Task] = []

            for row in updated_rows:
                error_record = factory(row.command)
                detail_copy = (
                    copy.deepcopy(error_record.detail)
                    if error_record.detail is not None
                    else None
                )
                if detail_copy is not None:
                    _require_json_serializable(detail_copy)
                error_snapshot = TaskErrorRecord(
                    code=error_record.code,
                    message=error_record.message,
                    detail=detail_copy,
                )
                error_updates.append(
                    {
                        "task_id": row.task_id,
                        "error": error_snapshot,
                    }
                )
                entry_inserts.append(
                    {
                        "task_id": row.task_id,
                        "sequence": row.last_sequence,
                        "event_type": EventLogEntryType.ERROR,
                        "message": error_message,
                        "data": copy.deepcopy(payload),
                        "datetime_reported": completed_at,
                    }
                )
                records.append(
                    Task(
                        task_id=row.task_id,
                        agent_id=row.agent_id,
                        command=row.command,
                        arguments=copy.deepcopy(row.arguments),
                        state=row.state,
                        error=TaskErrorRecord(
                            code=error_snapshot.code,
                            message=error_snapshot.message,
                            detail=copy.deepcopy(detail_copy)
                            if detail_copy is not None
                            else None,
                        ),
                        current_progress=(
                            CurrentProgress(
                                percent_complete=row.current_progress.percent_complete,
                                message=row.current_progress.message,
                                data=copy.deepcopy(row.current_progress.data),
                                datetime_reported=row.current_progress.datetime_reported,
                            )
                            if row.current_progress is not None
                            else None
                        ),
                        total_count=row.last_sequence + 1,
                        datetime_created=row.datetime_created,
                        datetime_started=row.datetime_started,
                        datetime_completed=row.datetime_completed,
                    )
                )

            await session.execute(update(TaskDBModel), error_updates)
            await session.execute(insert(TaskEventLogEntryDBModel), entry_inserts)

            records.sort(key=lambda record: (record.datetime_created, record.task_id))
            return records

    async def append_event_log_entry(
        self,
        task_id: uuid.UUID,
        event_type: EventLogEntryType,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
        datetime_reported: datetime | None = None,
    ) -> EventLogEntry:
        if message is not None and not isinstance(message, str):
            raise TypeError(
                f"message must be a string or None, got {type(message).__name__}."
            )
        payload = copy.deepcopy(dict(data)) if data is not None else {}
        _require_json_serializable(payload)
        reported_at = _normalize_utc(
            datetime_reported if datetime_reported is not None else utc_now()
        )

        async with self._session(action="append the task event log entry") as session:
            next_sequence = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state.in_(_PENDING_TASK_STATES),
                    )
                    .values(last_sequence=TaskDBModel.last_sequence + 1)
                    .returning(TaskDBModel.last_sequence)
                )
            ).one_or_none()
            if next_sequence is None:
                await _raise_missing_or_finished(session=session, task_id=task_id)

            entry_row = TaskEventLogEntryDBModel(
                task_id=task_id,
                sequence=next_sequence,
                event_type=event_type,
                message=message,
                data=payload,
                datetime_reported=reported_at,
            )
            session.add(entry_row)
            await session.flush()
            return entry_row.to_event_log_entry()

    async def update_progress(
        self,
        task_id: uuid.UUID,
        percent_complete: float = 0.0,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
        datetime_reported: datetime | None = None,
    ) -> CurrentProgress:
        if message is not None and not isinstance(message, str):
            raise TypeError(
                f"message must be a string or None, got {type(message).__name__}."
            )
        payload = copy.deepcopy(dict(data)) if data is not None else {}
        _require_json_serializable(payload)
        reported_at = _normalize_utc(
            datetime_reported if datetime_reported is not None else utc_now()
        )
        progress = CurrentProgress(
            percent_complete=percent_complete,
            message=message,
            data=payload,
            datetime_reported=reported_at,
        )

        async with self._session(action="update the task progress") as session:
            updated_progress = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state.in_(_PENDING_TASK_STATES),
                    )
                    .values(current_progress=progress)
                    .returning(TaskDBModel.current_progress)
                )
            ).one_or_none()
            if updated_progress is None:
                await _raise_missing_or_finished(session=session, task_id=task_id)
            return updated_progress

    async def clear_progress(self, task_id: uuid.UUID) -> None:
        async with self._session(action="clear the task progress") as session:
            updated_id = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state.in_(_PENDING_TASK_STATES),
                    )
                    .values(current_progress=None)
                    .returning(TaskDBModel.task_id)
                )
            ).one_or_none()
            if updated_id is None:
                await _raise_missing_or_finished(session=session, task_id=task_id)

    async def read_event_log_page(
        self,
        task_id: uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        async with self._session(action="read the task event log page") as session:
            task_row = await session.get(TaskDBModel, task_id)
            if task_row is None:
                raise DatabaseReferenceNotFoundError(
                    message=f"No task has the ID '{task_id}'."
                )
            return await _read_page_for_task_row(
                session=session,
                task_row=task_row,
                limit=limit,
                offset=offset,
                include_entries=include_entries,
            )

    async def delete_task_by_task_id(self, task_id: uuid.UUID) -> TaskDeletionResult:
        async with self._session(action="delete the task") as session:
            # Under PostgreSQL READ COMMITTED the conditional claim and the diagnostic
            # read take separate statement snapshots, so a task can finish between them.
            # Re-read the task fresh and, if it has become terminal, re-issue the claim
            # once rather than reporting a now-deletable task as undeletable. A terminal
            # state is final, so a single retry settles it; SQLite serializes writes and
            # never reaches the retry.
            for _ in range(2):
                # Changes nothing, but takes the write lock, so that the event log can be
                # read before it is deleted along with the task.
                claimed_row = (
                    await session.scalars(
                        update(TaskDBModel)
                        .where(
                            TaskDBModel.task_id == task_id,
                            TaskDBModel.state.in_(_TERMINAL_TASK_STATES),
                        )
                        .values(state=TaskDBModel.state)
                        .returning(TaskDBModel)
                    )
                ).one_or_none()
                if claimed_row is not None:
                    deletion = TaskDeletionResult(
                        deleted_task=claimed_row.to_domain_model(),
                        existing_task=None,
                        deleted_event_log_page=await _read_page_for_task_row(
                            session=session, task_row=claimed_row
                        ),
                    )
                    await session.execute(
                        delete(TaskDBModel).where(TaskDBModel.task_id == task_id)
                    )
                    return deletion

                existing_row = await session.get(
                    TaskDBModel, task_id, populate_existing=True
                )
                if (
                    existing_row is None
                    or existing_row.state not in _TERMINAL_TASK_STATES
                ):
                    return TaskDeletionResult(
                        deleted_task=None,
                        existing_task=(
                            existing_row.to_domain_model()
                            if existing_row is not None
                            else None
                        ),
                        deleted_event_log_page=None,
                    )

            return TaskDeletionResult(
                deleted_task=None,
                existing_task=existing_row.to_domain_model(),
                deleted_event_log_page=None,
            )
