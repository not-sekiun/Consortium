import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import JsonValue
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.api.models.task_models import TaskModel
from consortium.framework._core.event_logging.event_log import EventLog
from consortium.framework.objects.task_objects import Task, TaskErrorRecord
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
    DatabaseStateError,
)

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

    nested_list: list[JsonValue] = [1, 2]
    caller_args: dict[str, JsonValue] = {"path": "/etc/hosts", "nested": nested_list}
    task_a1 = await database.create(
        agent_id=agent_a,
        command="download",
        arguments=caller_args,
        channels={},
    )
    # Snapshot isolation: mutating caller input does not alter stored or returned data.
    nested_list.append(999)
    assert task_a1.arguments == {"path": "/etc/hosts", "nested": [1, 2]}
    assert task_a1.state == TaskState.QUEUED
    assert task_a1.error is None
    assert task_a1.current_progress is None
    assert task_a1.total_count == 0
    assert task_a1.datetime_created.utcoffset() == timedelta(0)
    assert task_a1.datetime_started is None
    assert task_a1.datetime_completed is None

    task_a2 = await database.create(
        agent_id=agent_a,
        command="ping",
        arguments={},
        channels={},
    )
    task_b1 = await database.create(
        agent_id=agent_b,
        command="shell",
        arguments={"cmd": "id"},
        channels={},
    )

    running_a2 = await database.mark_running(task_a2.task_id)
    assert running_a2 is not None
    assert running_a2.state == TaskState.RUNNING
    assert running_a2.datetime_started is not None

    # List queries respect ordering and filters. The ID decides between tasks created at
    # the same moment.
    def _in_order(*tasks: Task) -> list[uuid.UUID]:
        ordered = sorted(tasks, key=lambda task: (task.datetime_created, task.task_id))
        return [task.task_id for task in ordered]

    assert [t.task_id for t in await database.get_all()] == _in_order(
        task_a1, task_a2, task_b1
    )
    assert [t.task_id for t in await database.get_all(agent_id=agent_a)] == _in_order(
        task_a1, task_a2
    )
    assert [t.task_id for t in await database.get_all(status=TaskState.RUNNING)] == [
        task_a2.task_id
    ]
    assert [
        t.task_id
        for t in await database.get_all(agent_id=agent_b, status=TaskState.QUEUED)
    ] == [task_b1.task_id]

    # Single-task lookups support optional owner and status filters.
    assert await database.find(task_a2.task_id, agent_id=agent_b) is None
    assert await database.find(task_a2.task_id, status=TaskState.QUEUED) is None
    fetched = await database.find(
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
    task_and_page = await database.find_with_event_log_page(task_a2.task_id)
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
        reloaded = await fresh_db.find(task_a1.task_id)
        assert reloaded == task_a1
        assert reloaded is not None
        assert reloaded.datetime_created.utcoffset() == timedelta(0)
    finally:
        await fresh_engine.dispose()


async def test_duplicate_task_id_and_invalid_inputs_are_rejected(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()
    task = await database.create(
        agent_id=agent_id,
        command="ping",
        arguments={},
        channels={},
    )

    with pytest.raises(DatabaseIntegrityError) as exc_info:
        await database.create(
            agent_id=agent_id,
            command="ping",
            arguments={},
            channels={},
            task_id=task.task_id,
        )
    assert isinstance(exc_info.value.__cause__, IntegrityError)

    with pytest.raises(TypeError):
        await database.create(
            agent_id=agent_id,
            command="ping",
            arguments={"bad": object()},  # ty: ignore[invalid-argument-type]
            channels={},
        )

    with pytest.raises(ValueError):
        await database.create(
            agent_id=agent_id,
            command="ping",
            arguments={"nan": float("nan")},
            channels={},
        )


async def test_mark_running_only_transitions_from_queued(database: TasksDatabase):
    agent_id = uuid.uuid4()
    task = await database.create(
        agent_id=agent_id, command="ping", arguments={}, channels={}
    )

    running = await database.mark_running(task.task_id)
    assert running is not None
    assert running.state == TaskState.RUNNING
    assert running.datetime_started is not None

    # Second mark_running is a no-op and preserves original datetime_started.
    assert await database.mark_running(task.task_id) is None
    reloaded = await database.find(task.task_id)
    assert reloaded is not None
    assert reloaded.datetime_started == running.datetime_started

    # Missing task returns None.
    assert await database.mark_running(uuid.uuid4()) is None

    # Terminal task cannot transition to RUNNING.
    await database.complete(task.task_id, state=TaskState.SUCCEEDED)
    assert await database.mark_running(task.task_id) is None


async def test_complete_task_outcomes_and_previous_state_tracking(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()

    # Completing directly from QUEUED reports previous_state == QUEUED.
    queued_task = await database.create(
        agent_id=agent_id,
        command="fast",
        arguments={},
        channels={},
    )
    queued_result = await database.complete(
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
        await database.complete(
            queued_task.task_id,
            state=TaskState.ERRORED,
            error=TaskErrorRecord(code="ERR", message="late"),
            event_type=EventLogEntryType.ERROR,
            entry_message="should not append",
        )
        is None
    )
    page_after_noop = await database.get_event_log_page(queued_task.task_id)
    assert page_after_noop.total_count == 1

    # Completing from RUNNING without a terminal entry (log-only capability pattern).
    running_task = await database.create(
        agent_id=agent_id,
        command="log_only",
        arguments={},
        channels={},
    )
    await database.mark_running(running_task.task_id)
    await database.append_event_log_entry(
        running_task.task_id,
        event_type=EventLogEntryType.INFO,
        message="progress note",
    )
    log_only_result = await database.complete(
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
    failing_task = await database.create(
        agent_id=agent_id,
        command="fail_cmd",
        arguments={},
        channels={},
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
    failed_result = await database.complete(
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
    assert await database.complete(uuid.uuid4(), state=TaskState.SUCCEEDED) is None

    # Contract validation errors fail before opening a transaction.
    with pytest.raises(ValueError):
        await database.complete(failing_task.task_id, state=TaskState.RUNNING)
    with pytest.raises(ValueError):
        await database.complete(failing_task.task_id, state=TaskState.FAILED)
    with pytest.raises(ValueError):
        await database.complete(
            failing_task.task_id,
            state=TaskState.SUCCEEDED,
            error=error,
        )
    with pytest.raises(ValueError):
        await database.complete(
            failing_task.task_id,
            state=TaskState.SUCCEEDED,
            entry_message="dangling message",
        )


async def test_complete_task_and_append_roll_back_atomically_on_entry_insert_failure(
    engine: AsyncEngine,
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()
    task = await database.create(
        agent_id=agent_id, command="atomic", arguments={}, channels={}
    )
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

    # A failed `complete` must leave no partial terminal state or sequence increment.
    with pytest.raises(BaseDatabaseError):
        await database.complete(
            task.task_id,
            state=TaskState.ERRORED,
            error=TaskErrorRecord(code="ERR", message="boom"),
            event_type=EventLogEntryType.ERROR,
            entry_message="boom",
        )

    after_complete = await database.find(task.task_id)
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

    after_append = await database.find(task.task_id)
    assert after_append is not None
    assert after_append.total_count == 1
    assert await _count_entries_for_task(engine=engine, task_id=task.task_id) == 1

    # A failed bulk recovery must also roll back every task update.
    with pytest.raises(BaseDatabaseError):
        await database.recover_interrupted()

    after_bulk = await database.find(task.task_id)
    assert after_bulk is not None
    assert after_bulk.state == TaskState.RUNNING
    assert after_bulk.error is None
    assert after_bulk.datetime_completed is None
    assert after_bulk.total_count == 1


async def test_concurrent_appends_produce_unique_contiguous_sequences(
    database: TasksDatabase,
    db_file: pathlib.Path,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="spam",
        arguments={},
        channels={},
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
        page = await fresh_db.get_event_log_page(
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
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="upload",
        arguments={},
        channels={},
    )

    p1 = await database.update_progress(
        task.task_id,
        message="quarter",
        percent_complete=25,
        data={"bytes": 250},
    )
    assert p1.percent_complete == 25.0
    assert isinstance(p1.percent_complete, float)
    assert p1.message == "quarter"
    assert p1.data == {"bytes": 250}
    assert p1.datetime_reported.utcoffset() == timedelta(0)

    p2 = await database.update_progress(
        task.task_id,
        message="three quarters",
        percent_complete=75.5,
        data={"bytes": 755},
    )
    page = await database.get_event_log_page(task.task_id)
    assert page.current_progress == p2
    assert page.total_count == 0
    assert page.entries == ()

    await database.clear_progress(task.task_id)
    cleared_page = await database.get_event_log_page(task.task_id)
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

    # Invalid percentages fail before touching SQL.
    for bad_percent in (-0.1, 100.1, float("nan")):
        with pytest.raises(ValueError):
            await database.update_progress(task.task_id, percent_complete=bad_percent)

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
        await database.get_event_log_page(missing_id)


@pytest.mark.parametrize("entry_count", [0, 1, 3, 10])
async def test_pagination_matches_in_memory_event_log_across_all_ranges(
    database: TasksDatabase,
    entry_count: int,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="paginate",
        arguments={},
        channels={},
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
            message="halfway", percent_complete=50.0, data={"done": entry_count}
        )
        await database.update_progress(
            task.task_id,
            message="halfway",
            percent_complete=50.0,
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
                actual = await database.get_event_log_page(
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
    missing = await database.delete(uuid.uuid4())
    assert missing.deleted_task is None
    assert missing.existing_task is None

    # QUEUED task -> not deleted, existing_task returned -> 409.
    queued = await database.create(
        agent_id=agent_id,
        command="queued_cmd",
        arguments={"k": "v"},
        channels={},
    )
    await database.append_event_log_entry(
        queued.task_id, event_type=EventLogEntryType.INFO, message="queued log"
    )
    progress = await database.update_progress(
        queued.task_id, message="waiting", percent_complete=10.0
    )

    # Unrelated task whose entries must survive cascade.
    survivor = await database.create(
        agent_id=agent_id,
        command="survivor",
        arguments={},
        channels={},
    )
    await database.append_event_log_entry(
        survivor.task_id, event_type=EventLogEntryType.INFO, message="keep me"
    )

    queued_delete = await database.delete(queued.task_id)
    assert queued_delete.deleted_task is None
    assert queued_delete.existing_task is not None
    assert queued_delete.existing_task.state == TaskState.QUEUED

    # Finished, with entries and progress -> deleted, snapshot authoritative, cascaded.
    await database.complete(queued.task_id, state=TaskState.SUCCEEDED)
    queued_delete = await database.delete(queued.task_id)
    assert queued_delete.existing_task is None
    assert queued_delete.deleted_task is not None
    assert queued_delete.deleted_task.task_id == queued.task_id
    assert queued_delete.deleted_task.total_count == 1
    assert queued_delete.deleted_task.current_progress == progress
    assert await database.find(queued.task_id) is None
    assert await _count_entries_for_task(engine=engine, task_id=queued.task_id) == 0
    assert await _count_entries_for_task(engine=engine, task_id=survivor.task_id) == 1

    # RUNNING task -> not deleted, existing_task returned -> 409; entries preserved.
    running = await database.create(
        agent_id=agent_id,
        command="running_cmd",
        arguments={},
        channels={},
    )
    await database.mark_running(running.task_id)
    await database.append_event_log_entry(
        running.task_id, event_type=EventLogEntryType.INFO, message="still running"
    )

    running_delete = await database.delete(running.task_id)
    assert running_delete.deleted_task is None
    assert running_delete.existing_task is not None
    assert running_delete.existing_task.task_id == running.task_id
    assert running_delete.existing_task.state == TaskState.RUNNING
    assert running_delete.existing_task.total_count == 1
    assert await _count_entries_for_task(engine=engine, task_id=running.task_id) == 1

    # Once terminal, delete succeeds and cascades entries.
    completed = await database.complete(
        running.task_id,
        state=TaskState.SUCCEEDED,
        event_type=EventLogEntryType.SUCCESS,
        entry_message="done",
    )
    assert completed is not None
    terminal_delete = await database.delete(running.task_id)
    assert terminal_delete.existing_task is None
    assert terminal_delete.deleted_task == completed.task
    assert await _count_entries_for_task(engine=engine, task_id=running.task_id) == 0
    assert await _count_entries_for_task(engine=engine, task_id=survivor.task_id) == 1


async def test_recover_interrupted_tasks_across_restart_lifetime(
    db_file: pathlib.Path,
):
    agent_a = uuid.uuid4()
    agent_b = uuid.uuid4()

    # Lifetime 1: create pending and terminal tasks, then close the engine.
    engine_1 = await _create_file_backed_engine(db_file=db_file)
    try:
        db_1 = TasksDatabase(session_factory=create_session_factory(engine=engine_1))
        queued = await db_1.create(
            agent_id=agent_a,
            command="cmd_queued",
            arguments={},
            channels={},
        )
        running = await db_1.create(
            agent_id=agent_b,
            command="cmd_running",
            arguments={"a": 1},
            channels={},
        )
        await db_1.mark_running(running.task_id)
        await db_1.append_event_log_entry(
            running.task_id, event_type=EventLogEntryType.INFO, message="before crash"
        )
        finished = await db_1.create(
            agent_id=agent_a,
            command="cmd_done",
            arguments={},
            channels={},
        )
        await db_1.mark_running(finished.task_id)
        await db_1.complete(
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
        recovered = await db_2.recover_interrupted()

        assert {t.task_id for t in recovered} == {queued.task_id, running.task_id}
        for rec in recovered:
            assert rec.state == TaskState.ERRORED
            assert rec.error is not None
            assert DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE in rec.error.message
            assert rec.datetime_completed is not None

        running_page = await db_2.get_event_log_page(running.task_id)
        assert running_page.total_count == 2
        assert [e.message for e in running_page.entries] == [
            "before crash",
            DEFAULT_STARTUP_RECOVERY_ERROR_MESSAGE,
        ]
        assert running_page.entries[1].event_type == EventLogEntryType.ERROR

        finished_reloaded = await db_2.find(finished.task_id)
        assert finished_reloaded is not None
        assert finished_reloaded.state == TaskState.SUCCEEDED
        finished_page = await db_2.get_event_log_page(finished.task_id)
        assert finished_page.total_count == 1
        assert finished_page.entries[0].message == "completed cleanly"

        # Running recovery again is idempotent.
        assert await db_2.recover_interrupted() == []
    finally:
        await engine_2.dispose()


async def test_concurrent_transitions_and_deletes_have_single_winner(
    database: TasksDatabase,
):
    agent_id = uuid.uuid4()

    # 10 concurrent mark_running calls: exactly one wins.
    run_task = await database.create(
        agent_id=agent_id,
        command="race_run",
        arguments={},
        channels={},
    )
    run_results = await asyncio.gather(
        *(database.mark_running(run_task.task_id) for _ in range(10))
    )
    run_winners = [result for result in run_results if result is not None]
    assert len(run_winners) == 1
    assert run_winners[0].state == TaskState.RUNNING

    # 10 concurrent `complete` calls: exactly one wins and writes one entry.
    complete_results = await asyncio.gather(
        *(
            database.complete(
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
    page = await database.get_event_log_page(run_task.task_id)
    assert page.total_count == 1
    assert len(page.entries) == 1

    # 10 concurrent `delete` calls: exactly one deletes the row.
    delete_results = await asyncio.gather(
        *(database.delete(run_task.task_id) for _ in range(10))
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
        await db.create(agent_id=agent_id, command="ping", arguments={}, channels={})
    with pytest.raises(BaseDatabaseError):
        await db.find(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.find_with_event_log_page(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.get_all()
    with pytest.raises(BaseDatabaseError):
        await db.mark_running(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.complete(task_id, state=TaskState.SUCCEEDED)
    with pytest.raises(BaseDatabaseError):
        await db.recover_interrupted()
    with pytest.raises(BaseDatabaseError):
        await db.append_event_log_entry(
            task_id, event_type=EventLogEntryType.INFO, message="x"
        )
    with pytest.raises(BaseDatabaseError):
        await db.update_progress(task_id, percent_complete=50.0)
    with pytest.raises(BaseDatabaseError):
        await db.clear_progress(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.get_event_log_page(task_id)
    with pytest.raises(BaseDatabaseError):
        await db.delete(task_id)


async def test_complete_task_snapshots_error_detail_before_await(
    database: TasksDatabase,
    monkeypatch,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="snap",
        arguments={},
        channels={},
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
        database.complete(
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
        task = await database.create(
            agent_id=uuid.uuid4(),
            command="bad_json",
            arguments={},
            channels={},
        )
        async with engine.begin() as conn:
            await conn.execute(
                text(f"UPDATE tasks SET {column} = :raw WHERE task_id = :id"),
                {"raw": raw_value, "id": task.task_id.hex},
            )
        with pytest.raises(BaseDatabaseError):
            await database.find(task.task_id)
        async with engine.begin() as conn:
            await conn.execute(
                text("DELETE FROM tasks WHERE task_id = :id"),
                {"id": task.task_id.hex},
            )


async def test_get_event_log_page_detects_delete_between_header_and_entries(
    engine: AsyncEngine,
    database: TasksDatabase,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="vanish",
        arguments={},
        channels={},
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
                # Execute on the same session to simulate PostgreSQL READ COMMITTED
                # visibility (SQLite explicit BEGIN holds a consistent WAL snapshot
                # across both SELECTs, so an external delete is not visible mid-read).
                await self._inner.execute(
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

    assert await wrapped_db.find_with_event_log_page(task.task_id) is None


async def test_complete_task_clear_started_clears_timestamp_and_reports_queued(
    database: TasksDatabase,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="ping",
        arguments={},
        channels={},
    )
    running = await database.mark_running(task_id=task.task_id)
    assert running is not None
    assert running.datetime_started is not None

    completed = await database.complete(
        task_id=task.task_id,
        state=TaskState.CANCELLED,
        clear_started=True,
    )
    assert completed is not None
    assert completed.previous_state == TaskState.QUEUED
    assert completed.task.state == TaskState.CANCELLED
    assert completed.task.datetime_started is None


@pytest.mark.parametrize(
    "terminal_state",
    [
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.ERRORED,
        TaskState.CANCELLED,
    ],
)
async def test_terminal_tasks_reject_event_log_and_progress_mutations(
    database: TasksDatabase,
    terminal_state: TaskState,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="immutable",
        arguments={},
        channels={},
    )
    await database.append_event_log_entry(
        task_id=task.task_id,
        event_type=EventLogEntryType.INFO,
        message="before finish",
    )
    progress = await database.update_progress(
        task_id=task.task_id, message="halfway", percent_complete=50.0
    )
    error = (
        None
        if terminal_state in (TaskState.SUCCEEDED, TaskState.CANCELLED)
        else TaskErrorRecord(code="ERR", message="failed")
    )
    await database.complete(task_id=task.task_id, state=terminal_state, error=error)

    with pytest.raises(DatabaseStateError) as append_exc:
        await database.append_event_log_entry(
            task_id=task.task_id,
            event_type=EventLogEntryType.INFO,
            message="too late",
        )
    assert append_exc.value.detail == {"state": terminal_state.value}

    with pytest.raises(DatabaseStateError) as progress_exc:
        await database.update_progress(
            task_id=task.task_id, message="too late", percent_complete=99.0
        )
    assert progress_exc.value.detail == {"state": terminal_state.value}

    with pytest.raises(DatabaseStateError) as clear_exc:
        await database.clear_progress(task_id=task.task_id)
    assert clear_exc.value.detail == {"state": terminal_state.value}

    # Persisted entries and progress must remain completely untouched.
    page = await database.get_event_log_page(task_id=task.task_id)
    assert page.total_count == 1
    assert [entry.message for entry in page.entries] == ["before finish"]
    assert page.current_progress == progress


# PostgreSQL refuses NUL in text, and no database can encode half of a surrogate pair. An
# agent can report either, and the rest of its message still has to be saved.
async def test_characters_that_text_columns_cannot_hold_are_replaced(
    database: TasksDatabase,
):
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="shell",
        arguments={},
        channels={},
    )
    await database.append_event_log_entry(
        task.task_id, event_type=EventLogEntryType.INFO, message="log\x00line"
    )
    completion = await database.complete(
        task.task_id,
        state=TaskState.SUCCEEDED,
        event_type=EventLogEntryType.SUCCESS,
        entry_message="out\x00put\ud800 \U0001f600\n",
    )

    assert completion is not None
    assert completion.task.state == TaskState.SUCCEEDED
    page = await database.get_event_log_page(task.task_id)
    assert [entry.message for entry in page.entries] == [
        "log\ufffdline",
        "out\ufffdput\ufffd \U0001f600\n",
    ]


# A response that holds half of a surrogate pair cannot be sent, so storing one anywhere in
# a task would make the listing of every task fail.
async def test_a_stored_task_can_always_be_sent_to_a_client(database: TasksDatabase):
    bad: dict[str, JsonValue] = {"bad\ud800": ["\udfff", {"nul": "a\x00b"}]}
    task = await database.create(
        agent_id=uuid.uuid4(),
        command="shell",
        arguments=bad,
        channels={},
    )
    await database.update_progress(task.task_id, message="bad\ud800", data=bad)
    await database.append_event_log_entry(
        task.task_id, event_type=EventLogEntryType.INFO, message="bad\ud800", data=bad
    )
    await database.complete(
        task.task_id,
        state=TaskState.FAILED,
        error=TaskErrorRecord(code="ERR", message="bad\ud800", detail=bad),
        event_type=EventLogEntryType.FAILURE,
        entry_message="bad\ud800",
        entry_data=bad,
    )

    result = await database.find_with_event_log_page(task.task_id)
    assert result is not None
    stored, page = result
    model = TaskModel.model_validate(stored.to_json(event_log_page=page))
    assert TaskModel.model_validate_json(model.model_dump_json()) == model
    assert stored.error is not None
    assert stored.error.message == "bad\ufffd"
    # Only what cannot be sent is replaced.
    assert stored.arguments == {"bad\ufffd": ["\ufffd", {"nul": "a\x00b"}]}


_AGENT_A = uuid.UUID("aaaaaaaa-0000-4000-8000-000000000000")
_AGENT_B = uuid.UUID("bbbbbbbb-0000-4000-8000-000000000000")
# The IDs are not in the order of creation, and two tasks were created at once.
_FIRST = uuid.UUID("3fa80000-0000-4000-8000-000000000004")
_TIE_LOW = uuid.UUID("3fa81000-0000-4000-8000-000000000001")
_TIE_HIGH = uuid.UUID("3fa90000-0000-4000-8000-000000000002")
_LAST = uuid.UUID("f0000000-0000-4000-8000-000000000003")
_ALL = [_FIRST, _TIE_LOW, _TIE_HIGH, _LAST]


# Inserted directly, as `create` takes the time from the clock.
@pytest.fixture
async def stored_tasks(database: TasksDatabase, engine: AsyncEngine) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSession(engine) as session, session.begin():
        for task_id, agent_id, command, minute in (
            (_LAST, _AGENT_A, "upload", 2),
            (_TIE_HIGH, _AGENT_B, "Download_all", 1),
            (_TIE_LOW, _AGENT_A, "download 100%", 1),
            (_FIRST, _AGENT_A, "ls C:\\temp", 0),
        ):
            session.add(
                TaskDBModel(
                    task_id=task_id,
                    agent_id=agent_id,
                    command=command,
                    arguments={},
                    channels={},
                    state=TaskState.QUEUED,
                    last_sequence=-1,
                    datetime_created=start + timedelta(minutes=minute),
                )
            )


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, _ALL),
        ({"sort": "-datetime_created"}, _ALL[::-1]),
        ({"ids": [_LAST, _FIRST, _FIRST, uuid.UUID(int=0)]}, [_FIRST, _LAST]),
        ({"ids": []}, []),
        ({"id_prefix": "3"}, [_FIRST, _TIE_LOW, _TIE_HIGH]),
        ({"id_prefix": "3FA8"}, [_FIRST, _TIE_LOW]),
        ({"id_prefix": "3fa81000-00"}, [_TIE_LOW]),
        ({"id_prefix": str(_TIE_HIGH).upper()}, [_TIE_HIGH]),
        ({"id_prefix": _TIE_HIGH.hex}, [_TIE_HIGH]),
        ({"id_prefix": "xyz"}, []),
        ({"id_prefix": _TIE_HIGH.hex + "0"}, []),
        ({"search": "DOWNLOAD"}, [_TIE_LOW, _TIE_HIGH]),
        ({"search": "upload\x00x"}, []),
        ({"search": "%"}, [_TIE_LOW]),
        ({"search": "_"}, [_TIE_HIGH]),
        ({"search": "\\"}, [_FIRST]),
        ({"limit": 2}, [_FIRST, _TIE_LOW]),
        ({"offset": 3}, [_LAST]),
        ({"limit": 2, "offset": 2}, [_TIE_HIGH, _LAST]),
        ({"offset": 4}, []),
        # Filtered, then sorted, then paged.
        (
            {
                "agent_id": _AGENT_A,
                "status": TaskState.QUEUED,
                "ids": [_FIRST, _TIE_LOW, _TIE_HIGH],
                "id_prefix": "3fa",
                "search": "l",
                "sort": "-datetime_created",
                "limit": 1,
                "offset": 1,
            },
            [_FIRST],
        ),
    ],
)
async def test_get_all_tasks_filters_sorts_and_pages(
    database: TasksDatabase, stored_tasks: None, filters, expected
):
    assert [task.task_id for task in await database.get_all(**filters)] == expected


# More than either database takes as bound parameters.
async def test_get_all_tasks_takes_any_number_of_ids(
    database: TasksDatabase, stored_tasks: None
):
    ids = [uuid.uuid4() for _ in range(40_000)] + [_LAST]

    assert [task.task_id for task in await database.get_all(ids=ids)] == [_LAST]


async def test_get_all_with_no_ids_does_not_query():
    database = TasksDatabase(
        session_factory=Mock(side_effect=AssertionError("A session was opened."))
    )

    assert await database.get_all(ids=[]) == []
