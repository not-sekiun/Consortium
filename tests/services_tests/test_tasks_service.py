import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator

import pytest

from consortium.api.models.enums import EventType, TaskState
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityExecutionError,
)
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
from consortium.server.database.database_models import Base
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.services import tasks_service as tasks_service_module
from consortium.server.services.channels_service import ChannelsService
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

    async def trigger(self, event_type: EventType, message: str, data, **_kwargs):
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
) -> AsyncIterator[tuple[TasksService, _RecordingEventsService, TasksDatabase]]:
    engine = create_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'tasks_service.sqlite').as_posix()}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    try:
        events_service = _RecordingEventsService()
        tasks_database = TasksDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        tasks_service = TasksService(
            events_service=events_service,
            tasks_database=tasks_database,
            channels_service=ChannelsService(events_service=events_service),
        )
        yield tasks_service, events_service, tasks_database
    finally:
        await engine.dispose()


async def _create_task(
    tasks_service: TasksService,
    agent: _StubAgent,
    command: str = "mock_cmd",
) -> Task:
    return await tasks_service.create(
        agent_id=agent.agent_id,
        command=command,
        arguments={},
        channels={},
    )


def _an_error() -> TaskErrorRecord:
    return TaskErrorRecord.from_framework_error(
        AgentCapabilityExecutionError(
            agent_capability_name="mock_cmd",
            error_message="mock failure",
        )
    )


# --- record store queries ---


async def test_changing_a_serialized_task_does_not_change_the_task(services):
    tasks_service, _, _ = services
    task = await tasks_service.create(
        agent_id=uuid.uuid4(), command="scan", arguments={"hosts": ["a"]}, channels={}
    )

    task.to_json()["arguments"]["hosts"].append("b")

    assert task.arguments == {"hosts": ["a"]}


async def test_changing_the_error_of_a_serialized_task_does_not_change_the_task(
    services,
):
    tasks_service, _, _ = services
    task = await _create_task(tasks_service, _StubAgent())
    completion = await tasks_service.complete(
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
    tasks_service, _, _ = services
    first_agent = _StubAgent()
    second_agent = _StubAgent()
    queued_task = await _create_task(tasks_service, first_agent)
    running_task = await _create_task(tasks_service, first_agent)
    running_task = await tasks_service.mark_running(running_task.task_id)
    assert running_task is not None
    other_task = await _create_task(tasks_service, second_agent)

    assert await tasks_service.get_all(agent_id=first_agent.agent_id) == [
        queued_task,
        running_task,
    ]
    assert await tasks_service.get_all(
        agent_id=first_agent.agent_id,
        status=TaskState.RUNNING,
    ) == [running_task]
    assert await tasks_service.get_all(agent_id=second_agent.agent_id) == [other_task]
    # Lookups are canonicalized, so a differently cased ID still resolves.
    assert (
        await tasks_service.get(task_id=str(queued_task.task_id).upper()) == queued_task
    )


async def test_find_task_scopes_by_owner_and_state(services):
    tasks_service, _, _ = services
    agent = _StubAgent()
    other_agent = _StubAgent()
    task = await _create_task(tasks_service, agent)

    assert await tasks_service.find(task_id=task.task_id) == task
    assert (
        await tasks_service.find(task_id=task.task_id, agent_id=agent.agent_id) == task
    )
    assert (
        await tasks_service.find(task_id=task.task_id, agent_id=other_agent.agent_id)
        is None
    )
    assert (
        await tasks_service.find(task_id=task.task_id, status=TaskState.RUNNING) is None
    )
    # A non-UUID is reported as absent rather than as a malformed-input error.
    assert await tasks_service.find(task_id="not-a-uuid") is None


async def test_get_task_by_task_id_raises_for_unknown_and_malformed_ids(services):
    tasks_service, _, _ = services

    with pytest.raises(TaskNotFoundError):
        await tasks_service.get(task_id=uuid.uuid4())
    with pytest.raises(TaskNotFoundError):
        await tasks_service.get(task_id="not-a-uuid")


# --- deletion ---


@pytest.mark.parametrize(
    "state",
    [
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.ERRORED,
        TaskState.CANCELLED,
    ],
)
async def test_a_finished_task_can_be_deleted(services, state):
    tasks_service, events_service, _ = services
    task = await _create_task(tasks_service, _StubAgent())
    event_logger = tasks_service.create_event_logger(task_id=task.task_id)
    await event_logger.info("a note")
    await tasks_service.complete(
        task_id=task.task_id,
        state=state,
        error=(
            None if state in (TaskState.SUCCEEDED, TaskState.CANCELLED) else _an_error()
        ),
    )

    await tasks_service.delete(task_id=task.task_id)

    assert await tasks_service.find(task_id=task.task_id) is None
    # The event describes the task as it was when it was deleted, with its event log, which
    # can no longer be read.
    [deleted_event] = events_service.events_of_type(EventType.TASK_DELETED)
    assert deleted_event["status"]["state"] == state
    assert deleted_event["event_log"]["total_count"] == 1
    [entry] = deleted_event["event_log"]["entries"]
    assert entry["message"] == "a note"


@pytest.mark.parametrize("running", [False, True], ids=["queued", "running"])
async def test_deleting_an_unfinished_task_is_rejected_and_changes_nothing(
    services, running
):
    tasks_service, events_service, _ = services
    task = await _create_task(tasks_service, _StubAgent())
    if running:
        task = await tasks_service.mark_running(task.task_id)

    with pytest.raises(TaskNotDeletableError):
        await tasks_service.delete(task_id=task.task_id)

    assert await tasks_service.find(task_id=task.task_id) == task
    assert events_service.events_of_type(EventType.TASK_DELETED) == []


async def test_deleting_an_unknown_task_raises_not_found(services):
    tasks_service, _, _ = services

    with pytest.raises(TaskNotFoundError):
        await tasks_service.delete(task_id=uuid.uuid4())


async def test_concurrent_deletes_destroy_the_record_exactly_once(services):
    tasks_service, events_service, _ = services
    task = await _create_task(tasks_service, _StubAgent())
    await tasks_service.complete(task_id=task.task_id, state=TaskState.SUCCEEDED)

    results = await asyncio.gather(
        tasks_service.delete(task_id=task.task_id),
        tasks_service.delete(task_id=task.task_id),
        return_exceptions=True,
    )
    await asyncio.sleep(0)

    assert sum(result is None for result in results) == 1
    assert sum(isinstance(result, TaskNotFoundError) for result in results) == 1
    assert len(events_service.events_of_type(EventType.TASK_DELETED)) == 1
    assert await tasks_service.find(task_id=task.task_id) is None


# --- SQL event log store ---


async def test_sql_task_event_log_store_persists_entries_progress_and_errors(
    services,
):
    tasks_service, _, _ = services
    agent = _StubAgent()
    task = await _create_task(tasks_service, agent)
    event_logger = tasks_service.create_event_logger(task_id=task.task_id)

    await event_logger.info("hello", data={"k": 1})
    await event_logger.update_progress(message="working", percent_complete=40.0)

    page = await event_logger.get_page()
    assert page.total_count == 1
    assert page.current_progress is not None
    assert page.current_progress.message == "working"
    assert page.current_progress.percent_complete == 40.0
    assert [(e.sequence, e.message, e.data) for e in page.entries] == [
        (0, "hello", {"k": 1})
    ]

    await event_logger.clear_progress()
    assert await event_logger.get_current_progress() is None

    # After completing the task, mutations raise TaskAlreadyFinishedError and leave
    # persisted entries and progress unchanged; reading the event log still works.
    await event_logger.update_progress(message="almost done", percent_complete=80.0)
    kept_progress = await event_logger.get_current_progress()
    await tasks_service.complete(task_id=task.task_id, state=TaskState.SUCCEEDED)
    with pytest.raises(TaskAlreadyFinishedError):
        await event_logger.info(message="too late after finish")
    with pytest.raises(TaskAlreadyFinishedError):
        await event_logger.update_progress(percent_complete=90.0)
    with pytest.raises(TaskAlreadyFinishedError):
        await event_logger.clear_progress()
    page_after_finish = await event_logger.get_page()
    assert page_after_finish.total_count == 1
    assert [e.message for e in page_after_finish.entries] == ["hello"]
    assert page_after_finish.current_progress == kept_progress

    # After deleting the task, store operations surface TaskNotFoundError.
    await tasks_service.delete(task_id=task.task_id)
    with pytest.raises(TaskNotFoundError):
        await event_logger.info("too late")
    with pytest.raises(TaskNotFoundError):
        await event_logger.update_progress(percent_complete=50.0)
    with pytest.raises(TaskNotFoundError):
        await event_logger.clear_progress()
    with pytest.raises(TaskNotFoundError):
        await event_logger.get_page()


@pytest.fixture
def quick_append_retries(monkeypatch):
    # The real delays would make each of these tests take seconds.
    monkeypatch.setattr(tasks_service_module, "_APPEND_RETRY_DELAYS", (0.01, 0.01))


def _make_unavailable(monkeypatch, tasks_database, name: str, failures: int) -> None:
    original = getattr(tasks_database, name)
    remaining = failures

    async def _flaky(*args, **kwargs):
        nonlocal remaining
        if remaining > 0:
            remaining -= 1
            raise BaseDatabaseError(message="db offline")
        return await original(*args, **kwargs)

    monkeypatch.setattr(tasks_database, name, _flaky)


# A capability must not lose its task because its log could not be saved.
async def test_a_log_entry_is_saved_once_a_brief_database_outage_ends(
    services, monkeypatch, quick_append_retries
):
    tasks_service, _, tasks_database = services
    task = await _create_task(tasks_service, _StubAgent())
    event_logger = tasks_service.create_event_logger(task_id=task.task_id)

    _make_unavailable(
        monkeypatch, tasks_database, name="append_event_log_entry", failures=2
    )
    await event_logger.info("saved late")

    assert [e.message for e in await event_logger.get_events()] == ["saved late"]


async def test_logging_during_a_long_database_outage_is_dropped_without_raising(
    services, monkeypatch, quick_append_retries
):
    tasks_service, _, tasks_database = services
    task = await _create_task(tasks_service, _StubAgent())
    event_logger = tasks_service.create_event_logger(task_id=task.task_id)
    await event_logger.info("before")
    await event_logger.update_progress(message="before", percent_complete=10.0)
    before = await event_logger.get_page()

    with monkeypatch.context() as outage:
        for name in ("append_event_log_entry", "update_progress", "clear_progress"):
            _make_unavailable(outage, tasks_database, name=name, failures=10**9)
        await event_logger.info("lost")
        await event_logger.update_progress(message="lost", percent_complete=20.0)
        await event_logger.clear_progress()

    assert await event_logger.get_page() == before
    await event_logger.info("after")
    assert [e.message for e in await event_logger.get_events()] == ["before", "after"]


async def test_reading_a_log_during_a_database_outage_raises(services, monkeypatch):
    tasks_service, _, tasks_database = services
    task = await _create_task(tasks_service, _StubAgent())
    event_logger = tasks_service.create_event_logger(task_id=task.task_id)

    _make_unavailable(
        monkeypatch, tasks_database, name="get_event_log_page", failures=1
    )
    with pytest.raises(TasksDatabaseError) as exc_info:
        await event_logger.get_page()
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)


@pytest.mark.parametrize(
    "filters",
    [
        {"agent_id": "not-a-uuid"},
        {"ids": ["not-a-uuid"]},
        {"ids": []},
        {"id_prefix": "not-a-prefix"},
    ],
)
async def test_get_all_with_values_no_task_can_have_matches_nothing(services, filters):
    tasks_service, _, _ = services
    await _create_task(tasks_service, _StubAgent())

    assert await tasks_service.get_all(**filters) == []


async def test_get_all_leaves_out_ids_that_are_not_uuids(services):
    tasks_service, _, _ = services
    task = await _create_task(tasks_service, _StubAgent())

    tasks = await tasks_service.get_all(ids=["not-a-uuid", str(task.task_id).upper()])

    assert [found.task_id for found in tasks] == [task.task_id]


@pytest.mark.parametrize("page", [{"limit": 0}, {"limit": -1}, {"offset": -1}])
async def test_get_all_rejects_a_page_below_its_minimum(services, page):
    tasks_service, _, _ = services

    with pytest.raises(InvalidPageError):
        await tasks_service.get_all(**page)


async def test_listing_tasks_during_a_database_outage_raises(services, monkeypatch):
    tasks_service, _, tasks_database = services

    _make_unavailable(monkeypatch, tasks_database, name="get_all", failures=1)
    with pytest.raises(TasksDatabaseError) as exc_info:
        await tasks_service.get_all()
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)
