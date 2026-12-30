import copy
import json
import re
import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any, NoReturn

from pydantic import JsonValue
from sqlalchemy import bindparam, delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.api.models.task_models import TaskSort
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.utils import utc_now
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
)
from consortium.framework.objects.task_objects import Task, TaskErrorRecord
from consortium.server.database.database_models import (
    TaskDBModel,
    TaskEventLogEntryDBModel,
)
from consortium.server.database.sessions import BaseDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseReferenceNotFoundError,
    DatabaseStateError,
)
from consortium.server.utils.uuid_utils import uuid_prefix_bounds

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
    """Authoritative outcome of an atomic `complete` transition."""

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


# UTF-8 has no encoding for half of a surrogate pair. Once stored, no response with it could
# be sent, so one such text would make every task unreadable.
def _encodable(value: Any) -> Any:
    if isinstance(value, str):
        return re.sub(r"[\ud800-\udfff]", "\ufffd", value)
    if isinstance(value, dict):
        return {_encodable(key): _encodable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_encodable(item) for item in value]
    return value


# Returns a copy that is safe to store.
def _storable_json(value: Mapping[str, JsonValue]) -> dict[str, JsonValue]:
    # Fail before opening a transaction so non-serializable caller payloads propagate
    # as caller defects (TypeError / ValueError for NaN/Inf) rather than database errors.
    json.dumps(dict(value), allow_nan=False)
    return _encodable(dict(value))


# PostgreSQL also refuses NUL in a text column, though not in JSON. Agents can report it, and
# refusing it would lose the message it is part of.
def _storable_text(text: str | None) -> str | None:
    return _encodable(text).replace("\x00", "\ufffd") if text is not None else None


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
    current_progress = copy.deepcopy(task_row.current_progress)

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

    async def create(
        self,
        agent_id: uuid.UUID,
        command: str,
        arguments: Mapping[str, JsonValue],
        channels: Mapping[str, dict[str, str]],
        task_id: uuid.UUID | None = None,
    ) -> Task:
        arguments_copy = _storable_json(value=arguments)
        channels_copy = _storable_json(value=channels)
        async with self._session(action="create the task", write=True) as session:
            row = TaskDBModel(
                task_id=task_id if task_id is not None else uuid.uuid4(),
                agent_id=agent_id,
                command=command,
                arguments=arguments_copy,
                channels=channels_copy,
                state=TaskState.QUEUED,
                error=None,
                current_progress=None,
                last_sequence=-1,
                datetime_created=utc_now(),
                datetime_started=None,
                datetime_completed=None,
            )
            session.add(row)
            await session.flush()
            return row.to_domain_model()

    async def find(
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

    async def find_with_event_log_page(
        self,
        task_id: uuid.UUID,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> tuple[Task, EventLogPage] | None:
        async with self._session(action="get the task and event log page") as session:
            row = (
                await session.scalars(
                    select(TaskDBModel).where(TaskDBModel.task_id == task_id)
                )
            ).one_or_none()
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

    async def get_all(
        self,
        agent_id: uuid.UUID | None = None,
        status: TaskState | None = None,
        ids: Collection[uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: TaskSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Task]:
        statement = select(TaskDBModel)
        if agent_id is not None:
            statement = statement.where(TaskDBModel.agent_id == agent_id)
        if status is not None:
            statement = statement.where(TaskDBModel.state == status)
        if ids is not None:
            if not ids:
                return []
            # Written into the statement: there is no maximum, and both databases
            # limit the number of bound parameters.
            statement = statement.where(
                TaskDBModel.task_id.in_(
                    bindparam(
                        key="ids",
                        value=list(ids),
                        expanding=True,
                        literal_execute=True,
                    )
                )
            )
        if id_prefix is not None:
            bounds = uuid_prefix_bounds(prefix=id_prefix)
            if bounds is None:
                return []
            statement = statement.where(TaskDBModel.task_id.between(*bounds))
        if search is not None:
            # No stored text holds a NUL on PostgreSQL, and SQLite would search for
            # only what comes before it.
            if "\x00" in search:
                return []
            statement = statement.where(
                TaskDBModel.command.icontains(search, autoescape=True)
            )
        sort_column = {"datetime_created": TaskDBModel.datetime_created}[
            sort.removeprefix("-")
        ]
        order = (sort_column, TaskDBModel.task_id)
        if sort.startswith("-"):
            order = tuple(column.desc() for column in order)
        statement = statement.order_by(*order).limit(limit).offset(offset)

        async with self._session(action="get all tasks") as session:
            rows = (await session.scalars(statement)).all()
            return [row.to_domain_model() for row in rows]

    async def mark_running(self, task_id: uuid.UUID) -> Task | None:
        async with self._session(
            action="mark the task as running", write=True
        ) as session:
            row = (
                await session.scalars(
                    update(TaskDBModel)
                    .where(
                        TaskDBModel.task_id == task_id,
                        TaskDBModel.state == TaskState.QUEUED,
                    )
                    .values(
                        state=TaskState.RUNNING,
                        datetime_started=utc_now(),
                    )
                    .returning(TaskDBModel)
                )
            ).one_or_none()
            return row.to_domain_model() if row is not None else None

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
        if state not in _TERMINAL_TASK_STATES:
            raise ValueError(f"complete requires a terminal TaskState, got {state!r}.")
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
            error_snapshot = TaskErrorRecord(
                code=error.code,
                message=_encodable(error.message),
                detail=_storable_json(value=error.detail)
                if error.detail is not None
                else None,
            )

        entry_payload: dict[str, JsonValue] | None = None
        if event_type is not None:
            entry_payload = (
                _storable_json(value=entry_data) if entry_data is not None else {}
            )

        async with self._session(action="complete the task", write=True) as session:
            completed_at = utc_now()
            update_values: dict[str, Any] = {
                "state": state,
                "error": error_snapshot,
                "datetime_completed": completed_at,
            }
            if clear_started:
                update_values["datetime_started"] = None
            if event_type is not None:
                update_values["last_sequence"] = TaskDBModel.last_sequence + 1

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
                    message=_storable_text(text=entry_message),
                    data=entry_payload,
                    datetime_reported=completed_at,
                )
                session.add(entry_row)
                await session.flush()
                entry = entry_row.to_event_log_entry()

            return TaskCompletionResult(
                task=updated_row.to_domain_model(),
                previous_state=previous_state,
                entry=entry,
            )

    async def recover_interrupted(self) -> list[Task]:
        async with self._session(
            action="recover interrupted tasks", write=True
        ) as session:
            completed_at = utc_now()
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

            entry_inserts: list[dict[str, Any]] = []
            for row in updated_rows:
                row.error = TaskErrorRecord.from_framework_error(
                    error=AgentCapabilityExecutionError(
                        agent_capability_name=row.command,
                        error_message=DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
                    )
                )
                entry_inserts.append(
                    {
                        "task_id": row.task_id,
                        "sequence": row.last_sequence,
                        "event_type": EventLogEntryType.ERROR,
                        "message": DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
                        "data": {},
                        "datetime_reported": completed_at,
                    }
                )
            await session.flush()
            await session.execute(insert(TaskEventLogEntryDBModel), entry_inserts)

            records = [row.to_domain_model() for row in updated_rows]
            records.sort(key=lambda record: (record.datetime_created, record.task_id))
            return records

    async def append_event_log_entry(
        self,
        task_id: uuid.UUID,
        event_type: EventLogEntryType,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> EventLogEntry:
        if message is not None and not isinstance(message, str):
            raise TypeError(
                f"message must be a string or None, got {type(message).__name__}."
            )
        payload = _storable_json(value=data) if data is not None else {}
        reported_at = utc_now()

        async with self._session(
            action="append the task event log entry", write=True
        ) as session:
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
                message=_storable_text(text=message),
                data=payload,
                datetime_reported=reported_at,
            )
            session.add(entry_row)
            await session.flush()
            return entry_row.to_event_log_entry()

    async def update_progress(
        self,
        task_id: uuid.UUID,
        message: str | None = None,
        percent_complete: float = 0.0,
        data: Mapping[str, JsonValue] | None = None,
    ) -> CurrentProgress:
        if message is not None and not isinstance(message, str):
            raise TypeError(
                f"message must be a string or None, got {type(message).__name__}."
            )
        payload = _storable_json(value=data) if data is not None else {}
        progress = CurrentProgress(
            percent_complete=percent_complete,
            message=_encodable(message),
            data=payload,
        )

        async with self._session(
            action="update the task progress", write=True
        ) as session:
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
        async with self._session(
            action="clear the task progress", write=True
        ) as session:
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

    async def get_event_log_page(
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

    async def delete(self, task_id: uuid.UUID) -> TaskDeletionResult:
        async with self._session(action="delete the task", write=True) as session:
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
