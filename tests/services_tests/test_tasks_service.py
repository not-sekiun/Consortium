import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator

import pytest

from consortium.api.models.enums import EventLogEntryType, EventType, TaskState
from consortium.framework.agents._task_messages_queue import (
    END_OF_STREAM,
    TaskMessagesQueue,
)
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
)
from consortium.server.database.database_models import Base
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotDeletableError,
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.objects.task_objects import Task, TaskErrorRecord
from consortium.server.objects.task_runtime import TaskRuntime
from consortium.server.services.task_runtime_service import TaskRuntimeService
from consortium.server.services.tasks_service import TasksService

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _RecordingEventsService:
    # Captures the events the service emits so tests can assert on the payload a client
    # would actually receive, in particular the task state carried by TASK_DELETED.
    def __init__(self):
        self.events: list[tuple[EventType, dict]] = []

    async def trigger_event(self, event_type: EventType, message: str, data, **_kwargs):
        self.events.append((event_type, data))

    def events_of_type(self, event_type: EventType) -> list[dict]:
        return [data for recorded, data in self.events if recorded is event_type]


class _StubAgent:
    # TasksService only ever reads agent_id off the owner and formats it into log
    # messages, so a full Agent (which needs a configured listener, payload and agent
    # type) is not required to exercise the record store.
    def __init__(self):
        self.agent_id = uuid.uuid4()

    def __str__(self) -> str:
        return f"StubAgent({self.agent_id})"


@pytest.fixture
async def services(
    tmp_path: pathlib.Path,
) -> AsyncIterator[
    tuple[TasksService, TaskRuntimeService, _RecordingEventsService, TasksDatabase]
]:
    engine = create_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'tasks_service.sqlite').as_posix()}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        events_service = _RecordingEventsService()
        task_runtime_service = TaskRuntimeService()
        tasks_database = TasksDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        tasks_service = TasksService(
            events_service=events_service,
            task_runtime_service=task_runtime_service,
            tasks_database=tasks_database,
        )
        yield tasks_service, task_runtime_service, events_service, tasks_database
    finally:
        await engine.dispose()


async def _create_task(
    tasks_service: TasksService,
    agent: _StubAgent,
    command: str = "mock_cmd",
) -> Task:
    return await tasks_service._create_task(
        agent_id=agent.agent_id,
        command=command,
        arguments={},
    )


def _attach_runtime(
    task_runtime_service: TaskRuntimeService,
    task: Task,
    agent: _StubAgent,
    handler: asyncio.Task | None = None,
) -> tuple[TaskMessagesQueue, TaskMessagesQueue]:
    inbox = TaskMessagesQueue()
    outbox = TaskMessagesQueue()
    runtime = TaskRuntime()
    runtime.attach(handler=handler, inbox=inbox, outbox=outbox)
    task_runtime_service.attach_task_runtime(
        task_id=task.task_id,
        agent_id=agent.agent_id,
        task_runtime=runtime,
    )
    return inbox, outbox


def _an_error() -> TaskErrorRecord:
    return TaskErrorRecord.from_framework_error(
        AgentCapabilityExecutionError(
            agent_capability_name="mock_cmd",
            error_message="mock failure",
        )
    )


# --- record store queries ---


async def test_changing_a_serialized_task_does_not_change_the_task(services):
    tasks_service, _, _, _ = services
    task = await tasks_service._create_task(
        agent_id=uuid.uuid4(), command="scan", arguments={"hosts": ["a"]}
    )

    task.to_json()["arguments"]["hosts"].append("b")

    assert task.arguments == {"hosts": ["a"]}


async def test_changing_the_error_of_a_serialized_task_does_not_change_the_task(
    services,
):
    tasks_service, _, _, _ = services
    task = await _create_task(tasks_service, _StubAgent())
    completion = await tasks_service._complete_task(
        task_id=task.task_id,
        state=TaskState.FAILED,
        error=TaskErrorRecord.from_framework_error(
            AgentCapabilityExecutionError(
                agent_capability_name="scan",
                error_message="failed",
                detail={"hosts": ["a"]},
            )
        ),
    )

    completion.task.to_json()["status"]["error"]["detail"]["hosts"].append("b")

    assert completion.task.error.detail == {"hosts": ["a"]}


async def test_registered_tasks_are_queryable_by_owner_and_state(services):
    tasks_service, _, _, _ = services
    first_agent = _StubAgent()
    second_agent = _StubAgent()
    queued_task = await _create_task(tasks_service, first_agent)
    running_task = await _create_task(tasks_service, first_agent)
    running_task = await tasks_service._mark_task_running(running_task.task_id)
    assert running_task is not None
    other_task = await _create_task(tasks_service, second_agent)

    assert await tasks_service.get_all_tasks(agent_id=first_agent.agent_id) == [
        queued_task,
        running_task,
    ]
    assert await tasks_service.get_all_tasks(
        agent_id=first_agent.agent_id,
        status=TaskState.RUNNING,
    ) == [running_task]
    assert await tasks_service.get_all_tasks(agent_id=second_agent.agent_id) == [
        other_task
    ]
    # Lookups are canonicalized, so a differently cased ID still resolves.
    assert (
        await tasks_service.get_task_by_task_id(
            task_id=str(queued_task.task_id).upper()
        )
        == queued_task
    )


async def test_find_task_scopes_by_owner_and_state(services):
    tasks_service, _, _, _ = services
    agent = _StubAgent()
    other_agent = _StubAgent()
    task = await _create_task(tasks_service, agent)

    assert await tasks_service.find_task(task_id=task.task_id) == task
    assert (
        await tasks_service.find_task(task_id=task.task_id, agent_id=agent.agent_id)
        == task
    )
    assert (
        await tasks_service.find_task(
            task_id=task.task_id, agent_id=other_agent.agent_id
        )
        is None
    )
    assert (
        await tasks_service.find_task(task_id=task.task_id, status=TaskState.RUNNING)
        is None
    )
    # A non-UUID is reported as absent rather than as a malformed-input error.
    assert await tasks_service.find_task(task_id="not-a-uuid") is None


async def test_get_task_by_task_id_raises_for_unknown_and_malformed_ids(services):
    tasks_service, _, _, _ = services

    with pytest.raises(TaskNotFoundError):
        await tasks_service.get_task_by_task_id(task_id=uuid.uuid4())
    with pytest.raises(TaskNotFoundError):
        await tasks_service.get_task_by_task_id(task_id="not-a-uuid")


# --- deletion ---


async def test_deleting_a_queued_task_destroys_the_record_and_its_runtime(services):
    tasks_service, task_runtime_service, events_service, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    event_logger = tasks_service.create_event_logger_for_task(task_id=task.task_id)
    await event_logger.info("queued note")
    handler = asyncio.create_task(asyncio.Event().wait())
    inbox, outbox = _attach_runtime(task_runtime_service, task, agent, handler=handler)

    await tasks_service.delete_task_by_task_id(task_id=task.task_id)
    await asyncio.sleep(0)

    assert await tasks_service.find_task(task_id=task.task_id) is None
    assert task_runtime_service.get_task_runtime(task_id=task.task_id) is None
    assert handler.cancelled()
    # Immediate shutdown, so a reader parked on either queue observes end of stream
    # rather than the deleted task's buffered output.
    assert await inbox.get(timeout=0) is END_OF_STREAM
    assert await outbox.get(timeout=0) is END_OF_STREAM
    # Deletion emits the authoritative snapshot returned by DELETE ... RETURNING.
    deleted_events = events_service.events_of_type(EventType.TASK_DELETED)
    assert len(deleted_events) == 1
    assert deleted_events[0]["status"]["state"] == TaskState.QUEUED
    assert deleted_events[0]["event_log"]["total_count"] == 1


@pytest.mark.parametrize(
    "terminal_state",
    [TaskState.SUCCEEDED, TaskState.FAILED, TaskState.ERRORED],
)
async def test_terminal_tasks_are_deletable(services, terminal_state):
    tasks_service, task_runtime_service, _, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    await tasks_service._complete_task(
        task_id=task.task_id,
        state=terminal_state,
        error=None if terminal_state is TaskState.SUCCEEDED else _an_error(),
    )
    _attach_runtime(task_runtime_service, task, agent)

    await tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert await tasks_service.find_task(task_id=task.task_id) is None


async def test_deleting_a_running_task_is_rejected_and_changes_nothing(services):
    tasks_service, task_runtime_service, events_service, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    running = await tasks_service._mark_task_running(task.task_id)
    assert running is not None
    inbox, outbox = _attach_runtime(task_runtime_service, running, agent)

    with pytest.raises(TaskNotDeletableError):
        await tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert await tasks_service.find_task(task_id=task.task_id) == running
    assert task_runtime_service.get_task_runtime(task_id=task.task_id) is not None
    assert events_service.events_of_type(EventType.TASK_DELETED) == []
    with pytest.raises(TimeoutError):
        await inbox.get(timeout=0)
    with pytest.raises(TimeoutError):
        await outbox.get(timeout=0)


async def test_deleting_an_unknown_task_raises_not_found(services):
    tasks_service, _, _, _ = services

    with pytest.raises(TaskNotFoundError):
        await tasks_service.delete_task_by_task_id(task_id=uuid.uuid4())


async def test_concurrent_deletes_destroy_the_record_exactly_once(services):
    tasks_service, task_runtime_service, events_service, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    _attach_runtime(task_runtime_service, task, agent)

    results = await asyncio.gather(
        tasks_service.delete_task_by_task_id(task_id=task.task_id),
        tasks_service.delete_task_by_task_id(task_id=task.task_id),
        return_exceptions=True,
    )
    await asyncio.sleep(0)

    assert sum(result is None for result in results) == 1
    assert sum(isinstance(result, TaskNotFoundError) for result in results) == 1
    assert len(events_service.events_of_type(EventType.TASK_DELETED)) == 1
    assert await tasks_service.find_task(task_id=task.task_id) is None


async def test_deletion_prevents_a_later_promotion_to_running(services):
    tasks_service, task_runtime_service, _, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    _attach_runtime(task_runtime_service, task, agent)

    await tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert await tasks_service._mark_task_running(task_id=task.task_id) is None
    assert await tasks_service.find_task(task_id=task.task_id) is None


# --- agent teardown ---


async def test_error_pending_tasks_errors_queued_and_running_and_keeps_records(
    services,
):
    tasks_service, task_runtime_service, _, _ = services
    agent = _StubAgent()
    queued_task = await _create_task(tasks_service, agent)
    running_task = await _create_task(tasks_service, agent)
    await tasks_service._mark_task_running(running_task.task_id)
    handler = asyncio.create_task(asyncio.Event().wait())
    inbox, outbox = _attach_runtime(
        task_runtime_service, running_task, agent, handler=handler
    )

    errored_tasks = await tasks_service._error_pending_tasks_for_agent(
        agent=agent,
        error_message="agent removed",
    )

    assert {task.task_id for task in errored_tasks} == {
        queued_task.task_id,
        running_task.task_id,
    }
    for task_id in (queued_task.task_id, running_task.task_id):
        reloaded = await tasks_service.find_task(task_id=task_id)
        assert reloaded is not None
        assert reloaded.state == TaskState.ERRORED
        assert reloaded.datetime_completed is not None
        assert task_runtime_service.get_task_runtime(task_id=task_id) is None
        page = await tasks_service.read_event_log_page(task_id=task_id)
        assert len(page.entries) == 1
        assert page.entries[0].event_type is EventLogEntryType.ERROR
        assert page.entries[0].message == "agent removed"
        assert page.entries[0].data == {"agent_id": str(agent.agent_id)}
    assert handler.cancelled()
    assert await inbox.get(timeout=0) is END_OF_STREAM
    assert await outbox.get(timeout=0) is END_OF_STREAM


async def test_error_pending_tasks_leaves_already_terminal_tasks_alone(services):
    tasks_service, _, _, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    completed = await tasks_service._complete_task(
        task_id=task.task_id,
        state=TaskState.SUCCEEDED,
    )
    assert completed is not None

    errored_tasks = await tasks_service._error_pending_tasks_for_agent(
        agent=agent,
        error_message="agent removed",
    )

    assert errored_tasks == []
    reloaded = await tasks_service.find_task(task_id=task.task_id)
    assert reloaded == completed.task


async def test_error_pending_tasks_only_touches_the_removed_agents_tasks(services):
    tasks_service, _, _, _ = services
    removed_agent = _StubAgent()
    surviving_agent = _StubAgent()
    removed_task = await _create_task(tasks_service, removed_agent)
    surviving_task = await _create_task(tasks_service, surviving_agent)

    await tasks_service._error_pending_tasks_for_agent(
        agent=removed_agent,
        error_message="agent removed",
    )

    removed_reloaded = await tasks_service.find_task(task_id=removed_task.task_id)
    surviving_reloaded = await tasks_service.find_task(task_id=surviving_task.task_id)
    assert removed_reloaded is not None
    assert removed_reloaded.state == TaskState.ERRORED
    assert surviving_reloaded is not None
    assert surviving_reloaded.state == TaskState.QUEUED


# --- SQL event log store ---


async def test_sql_task_event_log_store_persists_entries_progress_and_errors(
    services,
    monkeypatch,
):
    tasks_service, _, _, tasks_database = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    event_logger = tasks_service.create_event_logger_for_task(task_id=task.task_id)

    entry = await event_logger.info("hello", data={"k": 1})
    assert entry.sequence == 0
    progress = await event_logger.update_progress(40.0, message="working")
    assert progress.percent_complete == 40.0

    page = await event_logger.get_page()
    assert page.total_count == 1
    assert page.current_progress == progress
    assert [e.message for e in page.entries] == ["hello"]

    await event_logger.clear_progress()
    assert await event_logger.get_current_progress() is None

    # After deleting the task, store operations surface TaskNotFoundError.
    await tasks_service.delete_task_by_task_id(task_id=task.task_id)
    with pytest.raises(TaskNotFoundError):
        await event_logger.info("too late")
    with pytest.raises(TaskNotFoundError):
        await event_logger.update_progress(50.0)
    with pytest.raises(TaskNotFoundError):
        await event_logger.clear_progress()
    with pytest.raises(TaskNotFoundError):
        await event_logger.get_page()

    # Underlying database failures convert to TasksDatabaseError.
    async def _boom(*_args, **_kwargs):
        raise BaseDatabaseError(message="db offline")

    monkeypatch.setattr(tasks_database, "append_event_log_entry", _boom)
    with pytest.raises(TasksDatabaseError):
        await event_logger.info("fails")


# --- terminal task retention ---


async def test_terminal_tasks_are_retained_and_their_runtimes_left_attached(services):
    tasks_service, task_runtime_service, events_service, _ = services
    agent = _StubAgent()
    terminal_task_ids = []
    for _ in range(25):
        task = await _create_task(tasks_service, agent)
        _attach_runtime(task_runtime_service, task, agent)
        await tasks_service._complete_task(
            task_id=task.task_id,
            state=TaskState.SUCCEEDED,
        )
        terminal_task_ids.append(task.task_id)

    await _create_task(tasks_service, agent)

    for task_id in terminal_task_ids:
        reloaded = await tasks_service.find_task(task_id=task_id)
        assert reloaded is not None
        assert reloaded.state == TaskState.SUCCEEDED
        assert task_runtime_service.get_task_runtime(task_id=task_id) is not None
    assert events_service.events_of_type(EventType.TASK_DELETED) == []
