import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import JsonValue
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.api.models.task_models import TaskModel
from consortium.framework._core.event_logging.event_log import EventLog
from consortium.server.database.database_models import (
    Base,
    TaskDBModel,
    TaskEventLogEntryDBModel,
)
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.tasks_database import (
    DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
    TasksDatabase,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
)
from consortium.server.objects.task_objects import TaskErrorRecord

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _create_file_backed_engine(db_file: pathlib.Path) -> AsyncEngine:
    engine = create_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine


@pytest.fixture
async def db_file(tmp_path: pathlib.Path) -> pathlib.Path:
    return tmp_path / "tasks.sqlite"


@pytest.fixture
async def engine(db_file: pathlib.Path) -> AsyncIterator[AsyncEngine]:
    engine = await _create_file_backed_engine(db_file=db_file)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def database(engine: AsyncEngine) -> TasksDatabase:
    return TasksDatabase(session_factory=create_session_factory(engine=engine))


async def _count_entries_for_task(engine: AsyncEngine, task_id: uuid.UUID) -> int:
    async with AsyncSession(engine) as session:
        count = await session.scalar(
            select(func.count())
            .select_from(TaskEventLogEntryDBModel)
            .where(TaskEventLogEntryDBModel.task_id == task_id)
        )
        return int(count or 0)


async def test_create_get_list_filter_and_wire_model_round_trip(
    database: TasksDatabase,
    db_file: pathlib.Path,
):
    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()
    created_a1 = datetime(2026, 12, 21, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    created_a2 = datetime(2026, 12, 21, 12, 5, tzinfo=UTC)
    created_b1 = datetime(2026, 12, 21, 12, 10, tzinfo=UTC)

    nested_list: list[JsonValue] = [1, 2]
    caller_args: dict[str, JsonValue] = {"path": "/etc/hosts", "nested": nested_list}
    task_a1 = await database.create_task(
        agent_id=agent_a,
        command="download",
        arguments=caller_args,
        datetime_created=created_a1,
    )
    # Snapshot isolation: mutating caller input does not alter stored or returned data.
    nested_list.append(999)
    assert task_a1.arguments == {"path": "/etc/hosts", "nested": [1, 2]}
    assert task_a1.state == TaskState.QUEUED
    assert task_a1.error is None
    assert task_a1.current_progress is None
    assert task_a1.total_count == 0
    assert task_a1.datetime_created == created_a1.astimezone(UTC)
    assert task_a1.datetime_created.utcoffset() == timedelta(0)
    assert task_a1.datetime_started is None
    assert task_a1.datetime_completed is None

    task_a2 = await database.create_task(
        agent_id=agent_a,
        command="ping",
        arguments={},
        datetime_created=created_a2,
    )
    task_b1 = await database.create_task(
        agent_id=agent_b,
        command="shell",
        arguments={"cmd": "id"},
        datetime_created=created_b1,
    )

    running_a2 = await database.mark_running(task_a2.task_id)
    assert running_a2 is not None
    assert running_a2.state == TaskState.RUNNING
    assert running_a2.datetime_started is not None

    # List queries respect ordering and filters.
    assert [t.task_id for t in await database.get_all_tasks()] == [
        task_a1.task_id,
        task_a2.task_id,
        task_b1.task_id,
    ]
    assert [t.task_id for t in await database.get_all_tasks(agent_id=agent_a)] == [
        task_a1.task_id,
        task_a2.task_id,
    ]
    assert [
        t.task_id for t in await database.get_all_tasks(status=TaskState.RUNNING)
    ] == [task_a2.task_id]
    assert [
        t.task_id
        for t in await database.get_all_tasks(agent_id=agent_b, status=TaskState.QUEUED)
    ] == [task_b1.task_id]

    # Single-task lookups support optional owner and status filters.
    assert await database.get_task_by_task_id(task_a2.task_id, agent_id=agent_b) is None
    assert (
        await database.get_task_by_task_id(task_a2.task_id, status=TaskState.QUEUED)
        is None
    )
    fetched = await database.get_task_by_task_id(
        task_a2.task_id, agent_id=agent_a, status=TaskState.RUNNING
    )
    assert fetched == running_a2

    # Validate wire model compatibility on both summary and detail JSON.
    await database.append_event_log_entry(
        task_a2.task_id,
        event_type=EventLogEntryType.INFO,
        message="started",
        data={"step": 1},
    )
    task_and_page = await database.get_task_with_event_log_page(task_a2.task_id)
    assert task_and_page is not None
    detail_task, detail_page = task_and_page
    summary_model = TaskModel.model_validate(detail_task.to_json())
    assert summary_model.event_log.total_count == 1
    assert summary_model.event_log.entries == []

    detail_model = TaskModel.model_validate(
        detail_task.to_json(event_log_page=detail_page)
    )
    assert detail_model.event_log.total_count == 1
    assert len(detail_model.event_log.entries) == 1
    assert detail_model.event_log.entries[0].message == "started"

    # Reopen from disk on a fresh engine to prove SQLite file durability and UTC reload.
    fresh_engine = create_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        fresh_db = TasksDatabase(
            session_factory=create_session_factory(engine=fresh_engine)
        )
        reloaded = await fresh_db.get_task_by_task_id(task_a1.task_id)
        assert reloaded == task_a1
        assert reloaded is not None
        assert reloaded.datetime_created.utcoffset() == timedelta(0)
    finally:
        await fresh_engine.dispose()


async def test_duplicate_task_id_and_invalid_inputs_are_rejected(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()
    task = await database.create_task(
        agent_id=agent_id,
        command="ping",
        arguments={},
    )

    with pytest.raises(DatabaseIntegrityError) as exc_info:
        await database.create_task(
            task_id=task.task_id,
            agent_id=agent_id,
            command="ping",
            arguments={},
        )
    assert isinstance(exc_info.value.__cause__, IntegrityError)

    with pytest.raises(TypeError):
        await database.create_task(
            agent_id=agent_id,
            command="ping",
            arguments={"bad": object()},  # ty: ignore[invalid-argument-type]
        )

    with pytest.raises(ValueError):
        await database.create_task(
            agent_id=agent_id,
            command="ping",
            arguments={"nan": float("nan")},
        )

    with pytest.raises(BaseDatabaseError):
        await database.create_task(
            agent_id=agent_id,
            command="ping",
            arguments={},
            datetime_created=datetime(2026, 12, 21, 12, 0),
        )


async def test_mark_running_only_transitions_from_queued(database: TasksDatabase):
    agent_id = uuid.uuid4()
    task = await database.create_task(agent_id=agent_id, command="ping", arguments={})

    started_at = datetime(2026, 12, 21, 13, 0, tzinfo=UTC)
    running = await database.mark_running(task.task_id, datetime_started=started_at)
    assert running is not None
    assert running.state == TaskState.RUNNING
    assert running.datetime_started == started_at

    # Second mark_running is a no-op and preserves original datetime_started.
    assert (
        await database.mark_running(
            task.task_id,
            datetime_started=started_at + timedelta(seconds=30),
        )
        is None
    )
    reloaded = await database.get_task_by_task_id(task.task_id)
    assert reloaded is not None
    assert reloaded.datetime_started == started_at

    # Missing task returns None.
    assert await database.mark_running(uuid.uuid4()) is None

    # Terminal task cannot transition to RUNNING.
    await database.complete_task(task.task_id, state=TaskState.SUCCEEDED)
    assert await database.mark_running(task.task_id) is None


async def test_complete_task_outcomes_and_previous_state_tracking(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()

    # Completing directly from QUEUED reports previous_state == QUEUED.
    queued_task = await database.create_task(
        agent_id=agent_id, command="fast", arguments={}
    )
    queued_result = await database.complete_task(
        queued_task.task_id,
        state=TaskState.SUCCEEDED,
        event_type=EventLogEntryType.SUCCESS,
        entry_message="done immediately",
        entry_data={"ok": True},
    )
    assert queued_result is not None
    assert queued_result.previous_state == TaskState.QUEUED
    assert queued_result.task.state == TaskState.SUCCEEDED
    assert queued_result.task.datetime_started is None
    assert queued_result.task.datetime_completed is not None
    assert queued_result.task.total_count == 1
    assert queued_result.entry is not None
    assert queued_result.entry.sequence == 0
    assert queued_result.entry.event_type == EventLogEntryType.SUCCESS
    assert queued_result.entry.message == "done immediately"
    assert queued_result.entry.data == {"ok": True}

    # Completing an already-terminal task is a 0-row no-op.
    assert (
        await database.complete_task(
            queued_task.task_id,
            state=TaskState.ERRORED,
            error=TaskErrorRecord(code="ERR", message="late"),
            event_type=EventLogEntryType.ERROR,
            entry_message="should not append",
        )
        is None
    )
    page_after_noop = await database.read_event_log_page(queued_task.task_id)
    assert page_after_noop.total_count == 1

    # Completing from RUNNING without a terminal entry (log-only capability pattern).
    running_task = await database.create_task(
        agent_id=agent_id, command="log_only", arguments={}
    )
    await database.mark_running(running_task.task_id)
    await database.append_event_log_entry(
        running_task.task_id,
        event_type=EventLogEntryType.INFO,
        message="progress note",
    )
    log_only_result = await database.complete_task(
        running_task.task_id,
        state=TaskState.SUCCEEDED,
    )
    assert log_only_result is not None
    assert log_only_result.previous_state == TaskState.RUNNING
    assert log_only_result.entry is None
    assert log_only_result.task.total_count == 1
    assert log_only_result.task.datetime_started is not None
    assert log_only_result.task.datetime_completed is not None

    # Completing to FAILED stores error and appends entry at next sequence.
    failing_task = await database.create_task(
        agent_id=agent_id, command="fail_cmd", arguments={}
    )
    await database.mark_running(failing_task.task_id)
    await database.append_event_log_entry(
        failing_task.task_id,
        event_type=EventLogEntryType.INFO,
        message="step 0",
    )
    error = TaskErrorRecord(
        code="AGENT_CAPABILITY_EXECUTION_ERROR",
        message="Access denied",
        detail={"path": "/root"},
    )
    failed_result = await database.complete_task(
        failing_task.task_id,
        state=TaskState.FAILED,
        error=error,
        event_type=EventLogEntryType.FAILURE,
        entry_message="Access denied",
        entry_data={"path": "/root"},
    )
    assert failed_result is not None
    assert failed_result.previous_state == TaskState.RUNNING
    assert failed_result.task.state == TaskState.FAILED
    assert failed_result.task.error == error
    assert failed_result.task.total_count == 2
    assert failed_result.entry is not None
    assert failed_result.entry.sequence == 1

    # Missing task returns None.
    assert await database.complete_task(uuid.uuid4(), state=TaskState.SUCCEEDED) is None

    # Contract validation errors fail before opening a transaction.
    with pytest.raises(ValueError):
        await database.complete_task(failing_task.task_id, state=TaskState.RUNNING)
    with pytest.raises(ValueError):
        await database.complete_task(failing_task.task_id, state=TaskState.FAILED)
    with pytest.raises(ValueError):
        await database.complete_task(
            failing_task.task_id,
            state=TaskState.SUCCEEDED,
            error=error,
        )
    with pytest.raises(ValueError):
        await database.complete_task(
            failing_task.task_id,
            state=TaskState.SUCCEEDED,
            entry_message="dangling message",
        )


async def test_complete_task_and_append_roll_back_atomically_on_entry_insert_failure(
    engine: AsyncEngine,
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()
    task = await database.create_task(agent_id=agent_id, command="atomic", arguments={})
    running = await database.mark_running(task.task_id)
    assert running is not None
    await database.append_event_log_entry(
        task.task_id,
        event_type=EventLogEntryType.INFO,
        message="entry 0",
    )

    # Install a real SQLite trigger that aborts any insert into task_event_log_entries.
    async with engine.begin() as conn:
        await conn.execute(
            text(
                """
                CREATE TRIGGER abort_entry_insert
                BEFORE INSERT ON task_event_log_entries
                BEGIN
                    SELECT RAISE(ABORT, 'simulated entry write failure');
                END;
                """
            )
        )

    # Failed complete_task must leave no partial terminal state or sequence increment.
    with pytest.raises(BaseDatabaseError):
        await database.complete_task(
            task.task_id,
            state=TaskState.ERRORED,
            error=TaskErrorRecord(code="ERR", message="boom"),
            event_type=EventLogEntryType.ERROR,
            entry_message="boom",
        )

    after_complete = await database.get_task_by_task_id(task.task_id)
    assert after_complete is not None
    assert after_complete.state == TaskState.RUNNING
    assert after_complete.error is None
    assert after_complete.datetime_completed is None
    assert after_complete.total_count == 1
    assert await _count_entries_for_task(engine=engine, task_id=task.task_id) == 1

    # Failed append_event_log_entry must also roll back last_sequence.
    with pytest.raises(BaseDatabaseError):
        await database.append_event_log_entry(
            task.task_id,
            event_type=EventLogEntryType.INFO,
            message="should roll back",
        )

    after_append = await database.get_task_by_task_id(task.task_id)
    assert after_append is not None
    assert after_append.total_count == 1
    assert await _count_entries_for_task(engine=engine, task_id=task.task_id) == 1

    # Failed bulk error_tasks_for_agent must also roll back every task update.
    with pytest.raises(BaseDatabaseError):
        await database.error_tasks_for_agent(
            agent_id=agent_id,
            error_message="agent disconnected",
        )

    after_bulk = await database.get_task_by_task_id(task.task_id)
    assert after_bulk is not None
    assert after_bulk.state == TaskState.RUNNING
    assert after_bulk.error is None
    assert after_bulk.datetime_completed is None
    assert after_bulk.total_count == 1


async def test_concurrent_appends_produce_unique_contiguous_sequences(
    database: TasksDatabase,
    db_file: pathlib.Path,
):
    task = await database.create_task(
        agent_id=uuid.uuid4(),
        command="spam",
        arguments={},
    )
    total_appends = 30

    appended = await asyncio.gather(
        *(
            database.append_event_log_entry(
                task.task_id,
                event_type=EventLogEntryType.INFO,
                message=f"msg-{index}",
                data={"index": index},
            )
            for index in range(total_appends)
        )
    )

    sequences = sorted(entry.sequence for entry in appended)
    assert sequences == list(range(total_appends))
    assert {entry.message for entry in appended} == {
        f"msg-{index}" for index in range(total_appends)
    }

    # Verify persisted state from a fresh engine on the same SQLite file.
    fresh_engine = create_engine(f"sqlite+aiosqlite:///{db_file.as_posix()}")
    try:
        fresh_db = TasksDatabase(
            session_factory=create_session_factory(engine=fresh_engine)
        )
        page = await fresh_db.read_event_log_page(
            task.task_id, limit=total_appends, offset=0
        )
        assert page.total_count == total_appends
        assert [entry.sequence for entry in page.entries] == list(range(total_appends))
    finally:
        await fresh_engine.dispose()


async def test_progress_replaces_in_place_clears_and_is_excluded_from_total_count(
    database: TasksDatabase,
    engine: AsyncEngine,
):
    task = await database.create_task(
        agent_id=uuid.uuid4(),
        command="upload",
        arguments={},
    )

    t1 = datetime(2026, 12, 21, 14, 0, tzinfo=timezone(timedelta(hours=2)))
    p1 = await database.update_progress(
        task.task_id,
        percent_complete=25,
        message="quarter",
        data={"bytes": 250},
        datetime_reported=t1,
    )
    assert p1.percent_complete == 25.0
    assert isinstance(p1.percent_complete, float)
    assert p1.message == "quarter"
    assert p1.data == {"bytes": 250}
    assert p1.datetime_reported == t1.astimezone(UTC)
    assert p1.datetime_reported.utcoffset() == timedelta(0)

    t2 = datetime(2026, 12, 21, 14, 1, tzinfo=UTC)
    p2 = await database.update_progress(
        task.task_id,
        percent_complete=75.5,
        message="three quarters",
        data={"bytes": 755},
        datetime_reported=t2,
    )
    page = await database.read_event_log_page(task.task_id)
    assert page.current_progress == p2
    assert page.total_count == 0
    assert page.entries == ()

    await database.clear_progress(task.task_id)
    cleared_page = await database.read_event_log_page(task.task_id)
    assert cleared_page.current_progress is None
    assert cleared_page.total_count == 0

    # Confirm cleared progress and unset error are SQL NULL rather than JSON 'null'.
    async with AsyncSession(engine) as session:
        progress_is_null = await session.scalar(
            select(TaskDBModel.current_progress.is_(None)).where(
                TaskDBModel.task_id == task.task_id
            )
        )
        error_is_null = await session.scalar(
            select(TaskDBModel.error.is_(None)).where(
                TaskDBModel.task_id == task.task_id
            )
        )
        assert progress_is_null is True
        assert error_is_null is True

    # Invalid percentages fail before touching SQL; naive progress timestamps are rejected.
    for bad_percent in (-0.1, 100.1, float("nan")):
        with pytest.raises(ValueError):
            await database.update_progress(task.task_id, percent_complete=bad_percent)
    with pytest.raises(BaseDatabaseError):
        await database.update_progress(
            task.task_id,
            percent_complete=10.0,
            datetime_reported=datetime(2026, 12, 21, 14, 0),
        )

    # Missing tasks raise DatabaseReferenceNotFoundError across event log operations.
    missing_id = uuid.uuid4()
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.append_event_log_entry(
            missing_id, event_type=EventLogEntryType.INFO, message="nope"
        )
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.update_progress(missing_id, percent_complete=10.0)
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.clear_progress(missing_id)
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.read_event_log_page(missing_id)


@pytest.mark.parametrize("entry_count", [0, 1, 3, 10])
async def test_pagination_matches_in_memory_event_log_across_all_ranges(
    database: TasksDatabase,
    entry_count: int,
):
    task = await database.create_task(
        agent_id=uuid.uuid4(),
        command="paginate",
        arguments={},
    )
    memory_log = EventLog(subject_id=task.task_id)

    for index in range(entry_count):
        await memory_log.append(
            event_type=EventLogEntryType.INFO,
            message=f"entry-{index}",
            data={"i": index},
        )
        await database.append_event_log_entry(
            task.task_id,
            event_type=EventLogEntryType.INFO,
            message=f"entry-{index}",
            data={"i": index},
        )

    if entry_count > 0:
        await memory_log.update_progress(
            percent_complete=50.0, message="halfway", data={"done": entry_count}
        )
        await database.update_progress(
            task.task_id,
            percent_complete=50.0,
            message="halfway",
            data={"done": entry_count},
        )

    offsets = [None, 0, 1, 2, 5, 9, 10, 15, -1, -2, -3, -10, -25]
    limits = [-1, 0, 1, 2, 3, 10, 20]

    for include_entries in (True, False):
        for offset in offsets:
            for limit in limits:
                expected = await memory_log.read_page(
                    limit=limit,
                    offset=offset,
                    include_entries=include_entries,
                )
                actual = await database.read_event_log_page(
                    task.task_id,
                    limit=limit,
                    offset=offset,
                    include_entries=include_entries,
                )

                assert actual.total_count == expected.total_count
                assert (actual.current_progress is None) == (
                    expected.current_progress is None
                )
                if (
                    actual.current_progress is not None
                    and expected.current_progress is not None
                ):
                    assert (
                        actual.current_progress.percent_complete
                        == expected.current_progress.percent_complete
                    )
                    assert (
                        actual.current_progress.message
                        == expected.current_progress.message
                    )
                    assert (
                        actual.current_progress.data == expected.current_progress.data
                    )

                assert [
                    (e.sequence, e.event_type, e.message, e.data)
                    for e in actual.entries
                ] == [
                    (e.sequence, e.event_type, e.message, e.data)
                    for e in expected.entries
                ]


async def test_delete_returning_distinguishes_states_and_cascades_entries(
    database: TasksDatabase,
    engine: AsyncEngine,
):
    agent_id = uuid.uuid4()

    # Missing task -> (None, None) -> 404.
    missing = await database.delete_task_by_task_id(uuid.uuid4())
    assert missing.deleted_task is None
    assert missing.existing_task is None

    # QUEUED task with entries + progress -> deleted, snapshot authoritative, cascaded.
    queued = await database.create_task(
        agent_id=agent_id, command="queued_cmd", arguments={"k": "v"}
    )
    await database.append_event_log_entry(
        queued.task_id, event_type=EventLogEntryType.INFO, message="queued log"
    )
    progress = await database.update_progress(
        queued.task_id, percent_complete=10.0, message="waiting"
    )

    # Unrelated task whose entries must survive cascade.
    survivor = await database.create_task(
        agent_id=agent_id, command="survivor", arguments={}
    )
    await database.append_event_log_entry(
        survivor.task_id, event_type=EventLogEntryType.INFO, message="keep me"
    )

    queued_delete = await database.delete_task_by_task_id(queued.task_id)
    assert queued_delete.existing_task is None
    assert queued_delete.deleted_task is not None
    assert queued_delete.deleted_task.task_id == queued.task_id
    assert queued_delete.deleted_task.state == TaskState.QUEUED
    assert queued_delete.deleted_task.total_count == 1
    assert queued_delete.deleted_task.current_progress == progress
    assert await database.get_task_by_task_id(queued.task_id) is None
    assert await _count_entries_for_task(engine=engine, task_id=queued.task_id) == 0
    assert await _count_entries_for_task(engine=engine, task_id=survivor.task_id) == 1

    # RUNNING task -> not deleted, existing_task returned -> 409; entries preserved.
    running = await database.create_task(
        agent_id=agent_id, command="running_cmd", arguments={}
    )
    await database.mark_running(running.task_id)
    await database.append_event_log_entry(
        running.task_id, event_type=EventLogEntryType.INFO, message="still running"
    )

    running_delete = await database.delete_task_by_task_id(running.task_id)
    assert running_delete.deleted_task is None
    assert running_delete.existing_task is not None
    assert running_delete.existing_task.task_id == running.task_id
    assert running_delete.existing_task.state == TaskState.RUNNING
    assert running_delete.existing_task.total_count == 1
    assert await _count_entries_for_task(engine=engine, task_id=running.task_id) == 1

    # Once terminal, delete succeeds and cascades entries.
    completed = await database.complete_task(
        running.task_id,
        state=TaskState.SUCCEEDED,
        event_type=EventLogEntryType.SUCCESS,
        entry_message="done",
    )
    assert completed is not None
    terminal_delete = await database.delete_task_by_task_id(running.task_id)
    assert terminal_delete.existing_task is None
    assert terminal_delete.deleted_task == completed.task
    assert await _count_entries_for_task(engine=engine, task_id=running.task_id) == 0
    assert await _count_entries_for_task(engine=engine, task_id=survivor.task_id) == 1


async def test_error_tasks_for_agent_only_affects_pending_tasks_of_that_agent(
    database: TasksDatabase,
):
    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()

    queued_a = await database.create_task(
        agent_id=agent_a, command="download", arguments={}
    )
    running_a = await database.create_task(
        agent_id=agent_a, command="upload", arguments={}
    )
    await database.mark_running(running_a.task_id)
    await database.append_event_log_entry(
        running_a.task_id, event_type=EventLogEntryType.INFO, message="in flight"
    )

    succeeded_a = await database.create_task(
        agent_id=agent_a, command="ping", arguments={}
    )
    await database.complete_task(
        succeeded_a.task_id,
        state=TaskState.SUCCEEDED,
        event_type=EventLogEntryType.SUCCESS,
        entry_message="pong",
    )

    running_b = await database.create_task(
        agent_id=agent_b, command="shell", arguments={}
    )
    await database.mark_running(running_b.task_id)

    completed_at = datetime(2026, 12, 21, 15, 0, tzinfo=UTC)
    errored = await database.error_tasks_for_agent(
        agent_id=agent_a,
        error_message="Agent was removed.",
        datetime_completed=completed_at,
    )

    assert {t.task_id for t in errored} == {queued_a.task_id, running_a.task_id}
    by_id = {t.task_id: t for t in errored}

    assert by_id[queued_a.task_id].state == TaskState.ERRORED
    assert by_id[queued_a.task_id].datetime_started is None
    assert by_id[queued_a.task_id].datetime_completed == completed_at
    queued_error = by_id[queued_a.task_id].error
    assert queued_error is not None
    assert "download" in queued_error.message
    assert "Agent was removed." in queued_error.message
    assert by_id[queued_a.task_id].total_count == 1

    assert by_id[running_a.task_id].state == TaskState.ERRORED
    assert by_id[running_a.task_id].datetime_started is not None
    assert by_id[running_a.task_id].datetime_completed == completed_at
    running_error = by_id[running_a.task_id].error
    assert running_error is not None
    assert "upload" in running_error.message
    assert by_id[running_a.task_id].total_count == 2

    running_a_page = await database.read_event_log_page(running_a.task_id)
    assert running_a_page.total_count == 2
    assert running_a_page.entries[-1].sequence == 1
    assert running_a_page.entries[-1].event_type == EventLogEntryType.ERROR
    assert running_a_page.entries[-1].message == "Agent was removed."
    assert running_a_page.entries[-1].data == {"agent_id": str(agent_a)}

    # Reload errored tasks from SQLite to confirm per-command errors persisted.
    for task_id, expected_record in by_id.items():
        assert await database.get_task_by_task_id(task_id) == expected_record

    # Already-terminal task for agent_a and pending task for agent_b are untouched.
    reloaded_succeeded = await database.get_task_by_task_id(succeeded_a.task_id)
    assert reloaded_succeeded is not None
    assert reloaded_succeeded.state == TaskState.SUCCEEDED
    assert reloaded_succeeded.total_count == 1

    reloaded_b = await database.get_task_by_task_id(running_b.task_id)
    assert reloaded_b is not None
    assert reloaded_b.state == TaskState.RUNNING
    assert reloaded_b.total_count == 0


async def test_recover_interrupted_tasks_across_restart_lifetime(
    db_file: pathlib.Path,
):
    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()

    # Lifetime 1: create pending and terminal tasks, then close the engine.
    engine_1 = await _create_file_backed_engine(db_file=db_file)
    try:
        db_1 = TasksDatabase(session_factory=create_session_factory(engine=engine_1))
        queued = await db_1.create_task(
            agent_id=agent_a, command="cmd_queued", arguments={}
        )
        running = await db_1.create_task(
            agent_id=agent_b, command="cmd_running", arguments={"a": 1}
        )
        await db_1.mark_running(running.task_id)
        await db_1.append_event_log_entry(
            running.task_id, event_type=EventLogEntryType.INFO, message="before crash"
        )
        finished = await db_1.create_task(
            agent_id=agent_a, command="cmd_done", arguments={}
        )
        await db_1.mark_running(finished.task_id)
        await db_1.complete_task(
            finished.task_id,
            state=TaskState.SUCCEEDED,
            event_type=EventLogEntryType.SUCCESS,
            entry_message="completed cleanly",
        )
    finally:
        await engine_1.dispose()

    # Lifetime 2: reopen same file and run startup recovery.
    engine_2 = await _create_file_backed_engine(db_file=db_file)
    try:
        db_2 = TasksDatabase(session_factory=create_session_factory(engine=engine_2))
        recovered = await db_2.recover_interrupted_tasks()

        assert {t.task_id for t in recovered} == {queued.task_id, running.task_id}
        for rec in recovered:
            assert rec.state == TaskState.ERRORED
            assert rec.error is not None
            assert DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE in rec.error.message
            assert rec.datetime_completed is not None

        running_page = await db_2.read_event_log_page(running.task_id)
        assert running_page.total_count == 2
        assert [e.message for e in running_page.entries] == [
            "before crash",
            DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
        ]
        assert running_page.entries[1].event_type == EventLogEntryType.ERROR

        finished_reloaded = await db_2.get_task_by_task_id(finished.task_id)
        assert finished_reloaded is not None
        assert finished_reloaded.state == TaskState.SUCCEEDED
        finished_page = await db_2.read_event_log_page(finished.task_id)
        assert finished_page.total_count == 1
        assert finished_page.entries[0].message == "completed cleanly"

        # Running recovery again is idempotent.
        assert await db_2.recover_interrupted_tasks() == []
    finally:
        await engine_2.dispose()


async def test_concurrent_transitions_and_deletes_have_single_winner(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()

    # 10 concurrent mark_running calls: exactly one wins.
    run_task = await database.create_task(
        agent_id=agent_id, command="race_run", arguments={}
    )
    run_results = await asyncio.gather(
        *(database.mark_running(run_task.task_id) for _ in range(10))
    )
    run_winners = [result for result in run_results if result is not None]
    assert len(run_winners) == 1
    assert run_winners[0].state == TaskState.RUNNING

    # 10 concurrent complete_task calls: exactly one wins and writes one entry.
    complete_results = await asyncio.gather(
        *(
            database.complete_task(
                run_task.task_id,
                state=TaskState.SUCCEEDED,
                event_type=EventLogEntryType.SUCCESS,
                entry_message=f"winner-{index}",
            )
            for index in range(10)
        )
    )
    complete_winners = [result for result in complete_results if result is not None]
    assert len(complete_winners) == 1
    assert complete_winners[0].previous_state == TaskState.RUNNING
    assert complete_winners[0].task.total_count == 1
    page = await database.read_event_log_page(run_task.task_id)
    assert page.total_count == 1
    assert len(page.entries) == 1

    # 10 concurrent delete_task_by_task_id calls: exactly one deletes the row.
    delete_results = await asyncio.gather(
        *(database.delete_task_by_task_id(run_task.task_id) for _ in range(10))
    )
    delete_winners = [
        result.deleted_task
        for result in delete_results
        if result.deleted_task is not None
    ]
    assert len(delete_winners) == 1
    assert delete_winners[0] == complete_winners[0].task
    assert all(
        result.existing_task is None
        for result in delete_results
        if result.deleted_task is None
    )


async def test_sqlalchemy_errors_wrap_as_base_database_error():
    failing_session = AsyncMock(spec=AsyncSession)
    failing_session.scalars.side_effect = SQLAlchemyError("boom")
    failing_session.get.side_effect = SQLAlchemyError("boom")
    failing_session.execute.side_effect = SQLAlchemyError("boom")
    failing_session.flush.side_effect = SQLAlchemyError("boom")

    ctx = AsyncMock()
    ctx.__aenter__.return_value = failing_session
    ctx.__aexit__.return_value = False
    factory = Mock(return_value=ctx)
    factory.begin.return_value = ctx

    db = TasksDatabase(session_factory=factory)
    task_id = uuid.uuid4()
    agent_id = uuid.uuid4()

    with pytest.raises(BaseDatabaseError):
        await db.create_task(agent_id=agent_id, command="ping", arguments={})
    with pytest.raises(BaseDatabaseError):
        await db.get_task_by_task_id(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.get_task_with_event_log_page(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.get_all_tasks()
    with pytest.raises(BaseDatabaseError):
        await db.mark_running(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.complete_task(task_id, state=TaskState.SUCCEEDED)
    with pytest.raises(BaseDatabaseError):
        await db.error_tasks_for_agent(agent_id, error_message="err")
    with pytest.raises(BaseDatabaseError):
        await db.recover_interrupted_tasks()
    with pytest.raises(BaseDatabaseError):
        await db.append_event_log_entry(
            task_id, event_type=EventLogEntryType.INFO, message="x"
        )
    with pytest.raises(BaseDatabaseError):
        await db.update_progress(task_id, percent_complete=50.0)
    with pytest.raises(BaseDatabaseError):
        await db.clear_progress(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.read_event_log_page(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.delete_task_by_task_id(task_id)


async def test_complete_task_snapshots_error_detail_before_await(
    database: TasksDatabase,
    monkeypatch,
):
    task = await database.create_task(
        agent_id=uuid.uuid4(), command="snap", arguments={}
    )
    shared_detail: dict[str, JsonValue] = {"value": "original"}
    error = TaskErrorRecord(
        code="ERR",
        message="failed",
        detail=shared_detail,
    )

    entered_tx = asyncio.Event()
    resume_tx = asyncio.Event()
    original_begin = database._session_factory.begin

    class _PausingBegin:
        def __init__(self) -> None:
            self._inner = original_begin()

        async def __aenter__(self):
            session = await self._inner.__aenter__()
            entered_tx.set()
            await resume_tx.wait()
            return session

        async def __aexit__(self, exc_type, exc, tb):
            return await self._inner.__aexit__(exc_type, exc, tb)

    monkeypatch.setattr(database._session_factory, "begin", lambda: _PausingBegin())

    complete_future = asyncio.create_task(
        database.complete_task(
            task.task_id,
            state=TaskState.FAILED,
            error=error,
            event_type=EventLogEntryType.FAILURE,
            entry_message="failed",
            entry_data=shared_detail,
        )
    )
    await entered_tx.wait()
    shared_detail["value"] = "mutated"
    resume_tx.set()

    result = await complete_future
    assert result is not None
    assert result.task.error is not None
    assert result.task.error.detail == {"value": "original"}
    assert result.entry is not None
    assert result.entry.data == {"value": "original"}


async def test_corrupt_task_json_columns_translate_to_base_database_error(
    engine: AsyncEngine,
    database: TasksDatabase,
):
    corrupt_cases = [
        ("current_progress", "{}"),
        ("current_progress", "{not-json"),
        (
            "current_progress",
            '{"percent_complete": 10.0, "message": {"bad": 1}, "data": {}, "datetime_reported": "2026-12-21T00:00:00+00:00"}',
        ),
        (
            "current_progress",
            '{"percent_complete": 10.0, "message": null, "data": {}, "datetime_reported": "9999-12-31T23:59:59-12:00"}',
        ),
        ("error", "{}"),
        ("error", "{not-json"),
        ("error", '{"code": 123, "message": null, "detail": null}'),
    ]

    for column, raw_value in corrupt_cases:
        task = await database.create_task(
            agent_id=uuid.uuid4(), command="bad_json", arguments={}
        )
        async with engine.begin() as conn:
            await conn.execute(
                text(f"UPDATE tasks SET {column} = :raw WHERE task_id = :id"),
                {"raw": raw_value, "id": task.task_id.hex},
            )
        with pytest.raises(BaseDatabaseError):
            await database.get_task_by_task_id(task.task_id)
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM tasks WHERE task_id = :id"),
                {"id": task.task_id.hex},
            )


async def test_bulk_error_snapshots_reused_error_detail_dict(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()
    task_a = await database.create_task(
        agent_id=agent_id, command="cmd_a", arguments={}
    )
    task_b = await database.create_task(
        agent_id=agent_id, command="cmd_b", arguments={}
    )
    shared_detail: dict[str, JsonValue] = {}

    def _reusing_factory(command: str) -> TaskErrorRecord:
        shared_detail["cmd"] = command
        return TaskErrorRecord(code="ERR", message=command, detail=shared_detail)

    errored = await database.error_tasks_for_agent(
        agent_id=agent_id,
        error_message="removed",
        error_factory=_reusing_factory,
    )
    assert len(errored) == 2
    for task_id, expected_cmd in ((task_a.task_id, "cmd_a"), (task_b.task_id, "cmd_b")):
        reloaded = await database.get_task_by_task_id(task_id)
        assert reloaded is not None
        assert reloaded.error is not None
        assert reloaded.error.detail == {"cmd": expected_cmd}


async def test_read_event_log_page_detects_delete_between_header_and_entries(
    engine: AsyncEngine,
    database: TasksDatabase,
):
    task = await database.create_task(
        agent_id=uuid.uuid4(), command="vanish", arguments={}
    )
    await database.append_event_log_entry(
        task.task_id, event_type=EventLogEntryType.INFO, message="only entry"
    )

    # Simulate a concurrent deletion landing between header SELECT and entries SELECT
    # by deleting the entries and header directly once the entries query starts.
    original_begin = database._session_factory.begin

    class _DeletingAfterHeaderSession:
        def __init__(self, inner: AsyncSession) -> None:
            self._inner = inner
            self._deleted = False

        async def get(self, *args, **kwargs):
            return await self._inner.get(*args, **kwargs)

        async def scalar(self, *args, **kwargs):
            return await self._inner.scalar(*args, **kwargs)

        async def scalars(self, statement, *args, **kwargs):
            result = await self._inner.scalars(statement, *args, **kwargs)
            if not self._deleted and "task_event_log_entries" not in str(statement):
                self._deleted = True
                async with engine.begin() as conn:
                    await conn.execute(
                        text("DELETE FROM tasks WHERE task_id = :id"),
                        {"id": task.task_id.hex},
                    )
            return result

    class _WrappingBegin:
        def __init__(self) -> None:
            self._ctx = original_begin()

        async def __aenter__(self):
            return _DeletingAfterHeaderSession(await self._ctx.__aenter__())

        async def __aexit__(self, exc_type, exc, tb):
            return await self._ctx.__aexit__(exc_type, exc, tb)

    wrapped_db = TasksDatabase(
        session_factory=Mock(begin=lambda: _WrappingBegin()),
    )

    assert await wrapped_db.get_task_with_event_log_page(task.task_id) is None
