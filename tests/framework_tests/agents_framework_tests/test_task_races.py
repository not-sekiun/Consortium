import asyncio

import pytest

from consortium.api.models.enums import EventLogEntryType, TaskState
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import TaskLaunchMessageModel
from consortium.framework.agents.agent_outcomes import Success
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    ParkedCapability,
    input_message,
)

pytestmark = pytest.mark.anyio


class _FastFinishCapability(ParkedCapability):
    name = "fast_finish"

    async def on_execute(self):
        await self.outbox.put(
            TaskLaunchMessageModel(
                task_id=self.task.task_id,
                command=self.task.command,
            )
        )
        await self.outbox.put(input_message(self.task, payload="after-launch"))
        return Success(message="finished before routing")


class _HandlerEscapingCapability(ParkedCapability):
    name = "handler_escape"

    async def execute(self, task_launch_message: TaskLaunchMessageModel):
        self.started.set()
        try:
            await self.on_execute()
        finally:
            for queue in (self.inbox, self.outbox):
                await queue.shutdown(immediate=False)

    async def on_execute(self):
        # Deliberately raises outside execute()'s classification contract so the
        # exception escapes _agent_capability_task_handler into its done-callback.
        raise RuntimeError("escaped handler defect")


# --- fast finish before routing ---


async def test_fast_capability_delivers_buffered_launch_message_after_completion(
    harness: AgentHarness,
    agent,
):
    task, _ = await harness.submit(agent, _FastFinishCapability)
    completed = await harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    assert completed.datetime_started is None

    # QUEUED -> RUNNING affects 0 rows because the task is already terminal; routing
    # checks existence and still delivers the buffered launch message and follow-up.
    first = await agent.get_next_task_message_by_task_id(
        task_id=task.task_id, timeout=1
    )
    assert isinstance(first, TaskLaunchMessageModel)
    assert first.task_id == task.task_id

    second = await agent.get_next_task_message_by_task_id(
        task_id=task.task_id, timeout=1
    )
    assert second == input_message(task, payload="after-launch")

    assert (
        await agent.get_next_task_message_by_task_id(task_id=task.task_id, timeout=1)
        is END_OF_STREAM
    )

    # Task remained SUCCEEDED and was never dragged back to RUNNING.
    after_drain = await agent.get_task_by_task_id(task_id=task.task_id)
    assert after_drain.state == TaskState.SUCCEEDED
    assert after_drain.datetime_started is None


async def test_routing_returns_end_of_stream_when_task_is_deleted_before_mark_running(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    task, capability = await harness.submit(agent)
    launch = TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
    await capability.outbox.put(launch)

    # Delete the task right when _mark_task_running is about to run so the launch
    # message was already dequeued from the outbox before deletion landed.
    original_mark_running = harness.tasks_service._mark_task_running

    async def _delete_then_mark_running(task_id):
        await harness.tasks_database.delete_task_by_task_id(task_id=task_id)
        return await original_mark_running(task_id=task_id)

    monkeypatch.setattr(
        harness.tasks_service, "_mark_task_running", _delete_then_mark_running
    )

    result = await agent.get_next_task_message_by_task_id(
        task_id=task.task_id, timeout=0
    )
    assert result is END_OF_STREAM


# --- agent teardown racing submit_task ---


@pytest.mark.parametrize("pause_point", ["before_insert", "after_insert"])
@pytest.mark.parametrize("removal", ["deregister", "delete"])
async def test_agent_teardown_racing_submit_task_leaves_no_orphan_queued_or_runtime(
    harness: AgentHarness,
    monkeypatch,
    pause_point: str,
    removal: str,
):
    agent = harness.register_agent()
    constructed = False

    class _TrackedCapability(ParkedCapability):
        name = "raced_cmd"

        def __init__(self, agent, task):
            nonlocal constructed
            constructed = True
            super().__init__(agent, task)

    harness.offer(_TrackedCapability)

    insert_paused = asyncio.Event()
    resume_insert = asyncio.Event()
    original_create_task = harness.tasks_database.create_task

    async def _pausing_create_task(**kwargs):
        if pause_point == "before_insert":
            insert_paused.set()
            await resume_insert.wait()
            return await original_create_task(**kwargs)
        created = await original_create_task(**kwargs)
        insert_paused.set()
        await resume_insert.wait()
        return created

    monkeypatch.setattr(harness.tasks_database, "create_task", _pausing_create_task)

    submit_future = asyncio.create_task(
        agent.submit_task(command=_TrackedCapability.name, arguments={})
    )
    await insert_paused.wait()

    if removal == "deregister":
        await harness.agents_service.deregister_agent_by_agent_id(
            agent_id=agent.agent_id
        )
    else:
        await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)

    resume_insert.set()

    with pytest.raises(AgentNotFoundError):
        await submit_future

    # No capability was constructed, no runtime was attached, and the inserted SQL row
    # is ERRORED (never left behind as an orphaned QUEUED task).
    assert not constructed
    assert harness.task_runtime_service.pop_all_for_agent(agent_id=agent.agent_id) == []
    tasks = await harness.tasks_service.get_all_tasks(agent_id=agent.agent_id)
    assert len(tasks) == 1
    assert tasks[0].state == TaskState.ERRORED
    assert tasks[0].error is not None
    assert tasks[0].datetime_completed is not None
    page = await harness.tasks_service.read_event_log_page(task_id=tasks[0].task_id)
    assert page.total_count == 1
    assert page.entries[0].event_type is EventLogEntryType.ERROR


# --- done-callback after delete and on database failure ---


async def test_done_callback_after_delete_does_not_emit_completion(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    callback_started = asyncio.Event()
    resume_callback = asyncio.Event()
    original_complete = harness.tasks_service._complete_task

    async def _pausing_complete(**kwargs):
        callback_started.set()
        await resume_callback.wait()
        return await original_complete(**kwargs)

    monkeypatch.setattr(harness.tasks_service, "_complete_task", _pausing_complete)

    task, _ = await harness.submit(agent, _HandlerEscapingCapability)
    await callback_started.wait()

    # Delete the task row before the done-callback's helper runs complete_task.
    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)
    resume_callback.set()

    for _ in range(10):
        await asyncio.sleep(0)

    assert await harness.tasks_service.find_task(task_id=task.task_id) is None
    assert harness.completions() == 0


async def test_done_callback_catches_database_errors_without_emitting_completion(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    db_attempted = asyncio.Event()

    async def _failing_complete(**_kwargs):
        db_attempted.set()
        raise BaseDatabaseError(message="db unavailable during done callback")

    monkeypatch.setattr(harness.tasks_database, "complete_task", _failing_complete)

    await harness.submit(agent, _HandlerEscapingCapability)
    await asyncio.wait_for(db_attempted.wait(), timeout=2)

    for _ in range(10):
        await asyncio.sleep(0)

    assert harness.completions() == 0


async def test_delete_after_completion_commit_does_not_drop_completion_event(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    class _InstantSuccess(ParkedCapability):
        name = "instant_success"

        async def on_execute(self):
            return Success(message="done before delete")

    entered_serialize = asyncio.Event()
    resume_serialize = asyncio.Event()
    original_read_page = harness.tasks_service.read_event_log_page

    async def _pausing_read_page(**kwargs):
        entered_serialize.set()
        await resume_serialize.wait()
        return await original_read_page(**kwargs)

    monkeypatch.setattr(
        harness.tasks_service, "read_event_log_page", _pausing_read_page
    )

    task, _ = await harness.submit(agent, _InstantSuccess)
    await asyncio.wait_for(entered_serialize.wait(), timeout=2)

    # Delete the now-terminal task while the handler is reading the tail page to
    # serialize AGENT_TASK_COMPLETED. Because the handler was already detached from
    # TaskRuntime upon commit, deletion must not cancel it or lose the event.
    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)
    resume_serialize.set()

    for _ in range(50):
        if harness.completions() == 1:
            break
        await asyncio.sleep(0.01)

    assert harness.completions() == 1


async def test_escaped_database_error_in_handler_does_not_leak_sql_params_in_logs(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    from loguru import logger
    from sqlalchemy.exc import StatementError

    from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
        TasksDatabaseError,
    )

    captured: list[str] = []
    sink_id = logger.add(lambda msg: captured.append(str(msg)), level="ERROR")
    try:
        secret_marker = "TOP_SECRET_SQL_BOUND_PARAM_99999"

        class _DbEscapingCapability(ParkedCapability):
            name = "db_escape"

            async def execute(self, task_launch_message: TaskLaunchMessageModel):
                self.started.set()
                raw_stmt_error = StatementError(
                    message="db fail",
                    statement="INSERT INTO task_event_log_entries VALUES (?)",
                    params={"data": secret_marker},
                    orig=RuntimeError("boom"),
                )
                db_err = BaseDatabaseError(message="Failed to write entry.")
                db_err.__cause__ = raw_stmt_error
                svc_err = TasksDatabaseError(
                    operation="append a task event log entry",
                    underlying_error=db_err.message,
                )
                svc_err.__cause__ = db_err
                raise svc_err

        await harness.submit(agent, _DbEscapingCapability)
        for _ in range(15):
            await asyncio.sleep(0)

        assert captured
        assert not any(secret_marker in line for line in captured)

        # Also cover ExceptionGroup wrapping a TasksDatabaseError chain.
        captured.clear()

        class _GroupedDbEscapingCapability(ParkedCapability):
            name = "grouped_db_escape"

            async def execute(self, task_launch_message: TaskLaunchMessageModel):
                self.started.set()
                raw_stmt_error = StatementError(
                    message="db fail",
                    statement="INSERT INTO task_event_log_entries VALUES (?)",
                    params={"data": secret_marker},
                    orig=RuntimeError("boom"),
                )
                db_err = BaseDatabaseError(message="Failed to write entry.")
                db_err.__cause__ = raw_stmt_error
                svc_err = TasksDatabaseError(
                    operation="append a task event log entry",
                    underlying_error=db_err.message,
                )
                svc_err.__cause__ = db_err
                raise ExceptionGroup("grouped failures", [svc_err])

        await harness.submit(agent, _GroupedDbEscapingCapability)
        for _ in range(15):
            await asyncio.sleep(0)

        assert captured
        assert not any(secret_marker in line for line in captured)
    finally:
        logger.remove(sink_id)


async def test_cancelled_delete_after_commit_still_tears_down_runtime_and_emits_event(
    harness: AgentHarness,
    agent,
    monkeypatch,
):
    from consortium.api.models.enums import EventType

    task, capability = await harness.submit(agent)
    original_delete = harness.tasks_database.delete_task_by_task_id
    committed = asyncio.Event()
    release_delete = asyncio.Event()

    async def _slow_returning_delete(task_id):
        result = await original_delete(task_id=task_id)
        committed.set()
        await release_delete.wait()
        return result

    monkeypatch.setattr(
        harness.tasks_database, "delete_task_by_task_id", _slow_returning_delete
    )

    delete_caller = asyncio.create_task(
        harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)
    )
    await asyncio.wait_for(committed.wait(), timeout=2)

    # Cancel caller after DB commit succeeded but before delete_task_by_task_id returned.
    delete_caller.cancel()
    release_delete.set()

    with pytest.raises(asyncio.CancelledError):
        await delete_caller

    for _ in range(50):
        if len(harness.events.events_of_type(EventType.TASK_DELETED)) == 1:
            break
        await asyncio.sleep(0.01)

    assert len(harness.events.events_of_type(EventType.TASK_DELETED)) == 1
    assert harness.task_runtime_service.get_task_runtime(task_id=task.task_id) is None
    assert await capability.outbox.get(timeout=0) is END_OF_STREAM
