import asyncio
import random
import uuid
from collections import Counter

import pytest
from loguru import logger

from consortium.api.models.enums import EventLogEntryType, EventType, TaskState
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import TaskLaunchMessageModel
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError,
    AgentCapabilityLaunchError,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotCancellableError,
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.objects import task_execution
from consortium.server.utils.background_task_utils import wait_for_background_tasks
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    ParkedCapability,
    input_message,
)

pytestmark = pytest.mark.anyio

# A task has to end exactly once, with a truthful outcome, whatever its capability, its
# agent, its operator and the database do. These tests drive real executions against a
# real database and only interfere with the timing or availability of the database.


class _ReturningCapability(ParkedCapability):
    outcome = None

    async def on_execute(self):
        return self.outcome


class _RaisingCapability(ParkedCapability):
    error: BaseException

    async def on_execute(self):
        raise self.error


class _FinishesWhenTold(ParkedCapability):
    def __init__(self, agent, task):
        super().__init__(agent, task)
        self.finish = asyncio.Event()

    async def on_execute(self):
        await self.finish.wait()
        return Success(message="done")


# Suppresses its own cancellation and reports success anyway.
class _SwallowingCapability(ParkedCapability):
    async def on_execute(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return Success(message="swallowed the cancellation")


# Suppresses the cancellation and then fails while cleaning up.
class _SwallowingThenRaisingCapability(ParkedCapability):
    async def on_execute(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ValueError("cleanup blew up") from None


# Does not stop at all until the test lets it.
class _UnstoppableCapability(ParkedCapability):
    release: asyncio.Event

    async def on_execute(self):
        while not self.release.is_set():
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                continue


def _fail_first_calls(monkeypatch, target, name, failures):
    """Make the first `failures` calls to a database method fail."""
    original = getattr(target, name)
    calls = 0

    async def _flaky(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls <= failures:
            raise BaseDatabaseError(message="database unavailable")
        return await original(*args, **kwargs)

    monkeypatch.setattr(target, name, _flaky)


def _pause(monkeypatch, target, name, before=True) -> tuple[asyncio.Event, ...]:
    """Hold the calls to a method just before or after they take effect."""
    original = getattr(target, name)
    paused, resume = asyncio.Event(), asyncio.Event()

    async def _pausing(*args, **kwargs):
        if not before:
            result = await original(*args, **kwargs)
        paused.set()
        await resume.wait()
        return await original(*args, **kwargs) if before else result

    monkeypatch.setattr(target, name, _pausing)
    return paused, resume


# The real delays would make a test of a long outage take most of a minute.
@pytest.fixture
def quick_save_retries(monkeypatch):
    monkeypatch.setattr(task_execution, "_SAVE_RETRY_DELAYS", (0.01,) * 3)
    monkeypatch.setattr(task_execution, "_SAVE_FALLBACK_RETRY_DELAY", 0.01)


@pytest.fixture
def warnings_and_errors():
    records = []
    sink_id = logger.add(
        lambda message: records.append(message.record), level="WARNING"
    )
    yield records
    logger.remove(sink_id)


# --- how a capability ends ---


@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        (None, TaskState.SUCCEEDED),
        (Success(message="done"), TaskState.SUCCEEDED),
        (Failure(message="deliberate failure"), TaskState.FAILED),
    ],
    ids=["none", "success", "failure"],
)
async def test_what_a_capability_returns_decides_the_outcome(
    harness, agent, outcome, state
):
    task, _ = await harness.submit(agent, _ReturningCapability, outcome=outcome)
    completed = await harness.wait_for_terminal(task.task_id)

    assert completed.state == state
    assert completed.datetime_completed is not None
    await harness.wait_for_completions()


# The last two are not part of the capability contract: a defect, and a capability that
# cancels itself. Neither may leave the task unfinished.
@pytest.mark.parametrize(
    "error",
    [
        AgentCapabilityLaunchError(message="it broke"),
        AgentCapabilityExecutionError(message="it broke"),
        RuntimeError("it broke"),
        asyncio.CancelledError(),
    ],
    ids=["launch-error", "execution-error", "defect", "cancels-itself"],
)
async def test_a_capability_that_raises_ends_its_task_as_errored(harness, agent, error):
    task, _ = await harness.submit(agent, _RaisingCapability, error=error)
    errored = await harness.wait_for_terminal(task.task_id)

    assert errored.state == TaskState.ERRORED
    assert ("cancelled" if str(error) == "" else "it broke") in errored.error.message
    assert errored.total_count == 1
    await harness.wait_for_completions()
    assert (
        await harness.outboxes(agent).get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=0
        )
        is END_OF_STREAM
    )


async def test_a_capability_that_cannot_be_constructed_ends_its_task_as_errored(
    harness, agent
):
    class _Unconstructable(ParkedCapability):
        name = "unconstructable"

        def __init__(self, agent, task):
            raise RuntimeError("startup failed")

    task = await harness.task(agent, _Unconstructable)
    errored = await harness.wait_for_terminal(task.task_id)

    assert errored.state == TaskState.ERRORED
    assert "startup failed" in errored.error.message
    assert errored.total_count == 1
    await harness.wait_for_completions()
    assert await harness.outboxes(agent).get_next_task_message_any(timeout=0) is None


async def test_a_capability_runs_with_the_services_of_its_agent_handler(harness, agent):
    handler_services = harness.agent_handler.services
    _, capability = await harness.submit(agent)

    assert capability.services.events_service is handler_services.events_service
    # Its file manager attributes what it creates to the capability's own agent.
    await capability.services.agent_file_manager_service.create_artifact_file(
        content=b"artifact"
    )
    created_for = handler_services.artifacts_service.create_artifact_file
    assert created_for.await_args.kwargs["agent_id"] == agent.agent_id


# A capability can finish before its agent collects anything. The task keeps its outcome
# and is never dragged back to RUNNING, and the agent still gets the messages.
async def test_messages_are_delivered_after_a_fast_capability_finished(harness, agent):
    class _FastFinish(ParkedCapability):
        async def on_execute(self):
            await self.outbox.put(
                TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            await self.outbox.put(input_message(self.task, payload="after-launch"))

    task, _ = await harness.submit(agent, _FastFinish)
    completed = await harness.wait_for_terminal(task.task_id)

    messages = [
        message
        async for message in harness.outboxes(agent).drain_task_messages_by_task_id(
            task_id=task.task_id
        )
    ]
    assert isinstance(messages[0], TaskLaunchMessageModel)
    assert messages[1:] == [input_message(task, payload="after-launch")]
    after = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
    assert after == completed
    assert after.datetime_started is None


# Empty or discarded outboxes are removed eagerly once their execution ends so they do
# not linger on idle agents.
@pytest.mark.parametrize("mode", ["empty-success", "cancelled"])
async def test_empty_or_discarded_outboxes_are_eagerly_removed_on_finish(
    harness, agent, mode
):
    outboxes = harness.outboxes(agent=agent)
    if mode == "empty-success":
        task, _ = await harness.submit(
            agent=agent,
            capability=_ReturningCapability,
            outcome=Success(message="done"),
        )
    else:
        task, capability = await harness.submit(agent=agent)
        await capability.outbox.put(
            task_message=input_message(task=task, buffered=True)
        )
        await harness.task_execution_service.cancel_task(task_id=task.task_id)

    await harness.wait_for_terminal(task_id=task.task_id)
    await harness.wait_for_completions()
    # No public surface exposes internal outbox map membership; check eager cleanup.
    assert task.task_id not in outboxes._outboxes


# If an agent collects a fast-succeeding capability's launch message while its completion
# write is paused or retrying, the legitimate start timestamp must be preserved.
async def test_collecting_launch_while_fast_success_is_saving_preserves_datetime_started(
    harness, agent, monkeypatch
):
    class _FastSuccessWithLaunch(ParkedCapability):
        async def on_execute(self):
            await self.outbox.put(
                task_message=TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            return Success(message="done")

    paused, resume = _pause(
        monkeypatch=monkeypatch,
        target=harness.tasks_database,
        name="complete_task",
        before=True,
    )
    task, _ = await harness.submit(agent=agent, capability=_FastSuccessWithLaunch)
    await asyncio.wait_for(paused.wait(), timeout=2)

    launch = await harness.outboxes(agent=agent).get_next_task_message_sequential(
        timeout=1
    )
    assert isinstance(launch, TaskLaunchMessageModel)
    running = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
    assert running.state == TaskState.RUNNING
    assert running.datetime_started is not None

    resume.set()
    completed = await harness.wait_for_terminal(task_id=task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    assert completed.datetime_started == running.datetime_started
    await harness.wait_for_completions()


# The operator has been told that the task did not work, and may have tasked the agent
# again. An agent that only now collected the first task would run the command twice.
@pytest.mark.parametrize("collected", [False, True], ids=["uncollected", "collected"])
@pytest.mark.parametrize("ending", ["raises", "returns-failure"])
async def test_a_task_that_failed_is_only_sent_to_an_agent_that_already_started_it(
    harness, agent, ending, collected
):
    class _LaunchesThenFails(_FinishesWhenTold):
        async def on_execute(self):
            await self.outbox.put(
                TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            await self.outbox.put(input_message(self.task, payload="after-launch"))
            await self.finish.wait()
            if ending == "raises":
                raise TimeoutError("the agent did not answer")
            return Failure(message="the agent did not answer")

    task, capability = await harness.submit(agent, _LaunchesThenFails)
    if collected:
        launch = await harness.agents_service.get_next_task_message_sequential(
            agent_id=agent.agent_id, timeout=1
        )
        assert isinstance(launch, TaskLaunchMessageModel)
    capability.finish.set()
    ended = await harness.wait_for_terminal(task.task_id)
    assert ended.state in (TaskState.ERRORED, TaskState.FAILED)

    delivered = await harness.agents_service.get_next_task_message_sequential(
        agent_id=agent.agent_id, timeout=0
    )
    assert delivered == (
        input_message(task, payload="after-launch") if collected else None
    )


# An agent that is already polling can collect the launch message just as its task fails. It
# then gets what follows too, or it would wait for the rest of a task that has ended.
@pytest.mark.parametrize("loop_turns", [0, 1, 5])
async def test_a_polling_agent_gets_all_or_nothing_of_a_task_that_fails_at_once(
    harness, agent, loop_turns
):
    class _LaunchesThenFailsAtOnce(ParkedCapability):
        async def on_execute(self):
            await self.outbox.put(
                TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            await self.outbox.put(input_message(self.task, payload="after-launch"))
            for _ in range(loop_turns):
                await asyncio.sleep(0)
            return Failure(message="failed at once")

    collected = []

    async def _poll():
        while message := await harness.outboxes(agent).get_next_task_message_sequential(
            timeout=0.2
        ):
            collected.append(message)

    polling = asyncio.create_task(_poll())
    await asyncio.sleep(0)
    task, _ = await harness.submit(agent, _LaunchesThenFailsAtOnce)
    await harness.wait_for_terminal(task.task_id)
    await polling

    assert len(collected) in (0, 2)


# --- stopping, here by removing the agent ---


# The stop decides the outcome however the capability reacts to it. Ignoring it is an
# extension bug the server recovers from, so it is reported in a warning naming the task. So
# is an error raised while cleaning up, as nothing else would show it.
@pytest.mark.parametrize(
    ("capability", "reported"),
    [
        (ParkedCapability, []),
        (_SwallowingCapability, ["WARNING"]),
        (_SwallowingThenRaisingCapability, ["ERROR"]),
        (_UnstoppableCapability, ["WARNING"]),
    ],
    ids=["propagates", "swallows", "swallows-then-raises", "never-stops"],
)
async def test_a_stop_ends_the_task_whatever_the_capability_does(
    harness: AgentHarness,
    monkeypatch,
    warnings_and_errors,
    capability: type[ParkedCapability],
    reported: list[str],
):
    # The real grace period would only make the unstoppable case slow.
    monkeypatch.setattr(task_execution, "_STOP_GRACE_PERIOD", 0.05)
    release = asyncio.Event()
    agent = harness.register_agent()
    task, _ = await harness.submit(agent, capability, release=release)

    # The unstoppable capability would hang the test runner if a failure left it running.
    try:
        await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)
        errored = await harness.wait_for_terminal(task.task_id)
    finally:
        release.set()

    assert errored.state == TaskState.ERRORED
    assert "deleted by an operator" in errored.error.message
    page = await harness.tasks_service.get_event_log_page(task_id=task.task_id)
    assert [entry.event_type for entry in page.entries] == [EventLogEntryType.ERROR]
    await harness.wait_for_completions()
    # The entry that ends the task is logged too, without naming the task.
    assert [
        record["level"].name
        for record in warnings_and_errors
        if str(task.task_id) in record["message"]
    ] == reported


@pytest.mark.parametrize("before_insert", [True, False])
@pytest.mark.parametrize("removal", ["deregister", "delete"])
async def test_an_agent_removed_during_submission_leaves_no_unfinished_task(
    harness: AgentHarness, monkeypatch, before_insert: bool, removal: str
):
    agent = harness.register_agent()

    class _Tracked(ParkedCapability):
        name = "tracked"
        instances = []

    paused, resume = _pause(
        monkeypatch, harness.tasks_database, "create_task", before=before_insert
    )
    submission = asyncio.create_task(harness.task(agent, _Tracked))
    await paused.wait()

    remove = getattr(harness.agents_service, f"{removal}_agent_by_agent_id")
    await remove(agent_id=agent.agent_id)
    resume.set()

    task = await submission
    errored = await harness.wait_for_terminal(task.task_id)
    assert errored.state == TaskState.ERRORED
    assert _Tracked.instances == []
    await harness.wait_for_completions()


async def test_a_result_that_came_before_the_stop_is_kept(harness, monkeypatch):
    agent = harness.register_agent()
    task, capability = await harness.submit(agent, _FinishesWhenTold)
    paused, resume = _pause(monkeypatch, harness.tasks_database, "complete_task")
    capability.finish.set()
    await paused.wait()

    await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)
    resume.set()

    completed = await harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    await harness.wait_for_completions()


# Such as one that tells its agent to exit. The stop and the result then arrive together.
async def test_a_capability_that_removes_its_own_agent_keeps_its_result(harness):
    class _RemovesItsAgent(ParkedCapability):
        async def on_execute(self):
            await harness.agents_service.deregister_agent_by_agent_id(
                agent_id=self.task.agent_id
            )
            return Success(message="agent exited")

    task, _ = await harness.submit(harness.register_agent(), _RemovesItsAgent)

    completed = await harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    await harness.wait_for_completions()


# --- cancelling ---


@pytest.mark.parametrize("launched", [False, True], ids=["queued", "running"])
async def test_cancelling_ends_a_task_as_cancelled(harness, agent, launched):
    task, capability = await harness.submit(agent)
    if launched:
        await harness.launch(agent, task, capability)

    await harness.task_execution_service.cancel_task(task_id=task.task_id)
    cancelled = await harness.wait_for_terminal(task.task_id)

    assert cancelled.state == TaskState.CANCELLED
    assert cancelled.error is None
    assert cancelled.datetime_completed is not None
    page = await harness.tasks_service.get_event_log_page(task_id=task.task_id)
    assert [entry.event_type for entry in page.entries] == [EventLogEntryType.WARNING]
    await harness.wait_for_completions()
    # A cancelled task is finished, so it can now be deleted.
    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)


# The agent must never see the launch message of a task cancelled before it collected it,
# even when it is just being handed over — and even if mark_running already committed
# datetime_started in SQL before cancellation ran.
@pytest.mark.parametrize(
    "before_commit", [True, False], ids=["before-sql", "after-sql"]
)
async def test_cancelling_during_a_delivery_keeps_the_launch_from_the_agent(
    harness, agent, monkeypatch, before_commit
):
    task, capability = await harness.submit(agent)
    await capability.outbox.put(
        TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
    )
    paused, resume = _pause(
        monkeypatch, harness.tasks_database, "mark_running", before=before_commit
    )
    delivery = asyncio.create_task(
        harness.outboxes(agent).get_next_task_message_sequential(timeout=0.2)
    )
    await paused.wait()

    await harness.task_execution_service.cancel_task(task_id=task.task_id)
    while not capability.cancelled:
        await asyncio.sleep(0)
    resume.set()

    assert await delivery is None
    cancelled = await harness.wait_for_terminal(task.task_id)
    assert cancelled.state == TaskState.CANCELLED
    assert cancelled.datetime_started is None


async def test_cancelling_an_unknown_task_is_not_found(harness):
    with pytest.raises(TaskNotFoundError):
        await harness.task_execution_service.cancel_task(task_id=uuid.uuid4())


async def test_cancelling_a_finished_task_is_refused(harness, agent):
    task, _ = await harness.submit(
        agent, _ReturningCapability, outcome=Success(message="done")
    )
    await harness.wait_for_terminal(task.task_id)

    with pytest.raises(TaskNotCancellableError):
        await harness.task_execution_service.cancel_task(task_id=task.task_id)


# A result the capability produced before the cancellation request stands.
async def test_a_result_that_came_before_the_cancel_is_kept(
    harness, agent, monkeypatch
):
    task, capability = await harness.submit(agent, _FinishesWhenTold)
    paused, resume = _pause(monkeypatch, harness.tasks_database, "complete_task")
    capability.finish.set()
    await paused.wait()

    await harness.task_execution_service.cancel_task(task_id=task.task_id)
    resume.set()

    completed = await harness.wait_for_terminal(task.task_id)
    assert completed.state == TaskState.SUCCEEDED
    await harness.wait_for_completions()


# The first stop wins: a cancel after the agent was removed keeps the removal outcome.
async def test_cancel_after_removal_keeps_the_removal_outcome(harness):
    agent = harness.register_agent()
    task, _ = await harness.submit(agent)
    await harness.agents_service.deregister_agent_by_agent_id(agent_id=agent.agent_id)

    # The execution is still live until its stop is applied, so cancel is accepted but
    # the earlier removal outcome is what the task ends with.
    try:
        await harness.task_execution_service.cancel_task(task_id=task.task_id)
    except TaskNotCancellableError:
        pass

    errored = await harness.wait_for_terminal(task.task_id)
    assert errored.state == TaskState.ERRORED
    await harness.wait_for_completions()


# --- stopping every task, for a server that is shutting down ---


async def test_stopping_every_task_returns_once_their_ends_are_saved(harness):
    agents = [harness.register_agent() for _ in range(2)]
    submitted = [await harness.submit(agent) for agent in agents]
    await harness.launch(agents[0], *submitted[0])

    await harness.task_execution_service.stop_all_tasks(timeout=5)

    for task, capability in submitted:
        ended = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
        assert ended.state == TaskState.ERRORED
        assert "shut down" in ended.error.message
        assert capability.cancelled
    await harness.wait_for_completions(len(submitted))


async def test_stopping_every_task_also_drains_tasks_submitted_while_stopping(
    harness, agent
):
    class _Tracked(ParkedCapability):
        name = "tracked"
        instances = []

    submitted_during_stop: list[asyncio.Task] = []

    class _SpawnsOnCancel(ParkedCapability):
        name = "spawns_on_cancel"

        async def on_execute(self):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                submitted_during_stop.append(
                    asyncio.create_task(harness.task(agent=agent, capability=_Tracked))
                )
                # Let the spawned submission register its execution run before exiting.
                await asyncio.sleep(0)
                raise

    first_task, _ = await harness.submit(agent=agent, capability=_SpawnsOnCancel)

    await harness.task_execution_service.stop_all_tasks(timeout=5)

    assert len(submitted_during_stop) == 1
    second_task = await submitted_during_stop[0]
    for task_id in (first_task.task_id, second_task.task_id):
        ended = await harness.tasks_service.get_task_by_task_id(task_id=task_id)
        assert ended.state == TaskState.ERRORED
    assert _Tracked.instances == []
    # No public property exposes active execution tasks; verify zero remain after stop.
    assert not harness.task_execution_service._execution_runs


# Plugins still run after the tasks are stopped, and can task an agent.
async def test_a_task_submitted_after_every_task_was_stopped_is_not_run(harness, agent):
    class _Tracked(ParkedCapability):
        name = "tracked"
        instances = []

    await harness.task_execution_service.stop_all_tasks(timeout=5)
    task = await harness.task(agent, _Tracked)

    ended = await harness.wait_for_terminal(task.task_id)
    assert ended.state == TaskState.ERRORED
    assert _Tracked.instances == []


# The next start of the server ends what could not be saved in time.
async def test_stopping_every_task_gives_up_on_a_database_that_is_down(
    harness, agent, monkeypatch, quick_save_retries
):
    task, capability = await harness.submit(agent)
    with monkeypatch.context() as patch:
        _fail_first_calls(patch, harness.tasks_database, "complete_task", 10**9)
        async with asyncio.timeout(2):
            await harness.task_execution_service.stop_all_tasks(timeout=0.1)
        # Lets the abandoned execution end while the database is still down.
        await asyncio.sleep(0.05)

    assert capability.cancelled
    await asyncio.sleep(0.05)
    unsaved = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
    assert unsaved.state == TaskState.QUEUED
    assert await harness.tasks_service.recover_interrupted_tasks()


# --- submitting ---


async def test_a_submitter_that_gives_up_does_not_stop_the_task(
    harness, agent, monkeypatch
):
    class _Instant(ParkedCapability):
        name = "instant"
        instances = []

        async def on_execute(self):
            return None

    paused, resume = _pause(monkeypatch, harness.tasks_database, "create_task")
    submission = asyncio.create_task(harness.task(agent, _Instant))
    await paused.wait()
    submission.cancel()
    with pytest.raises(asyncio.CancelledError):
        await submission
    resume.set()

    await harness.wait_for_completions()
    [task] = await harness.tasks_service.get_all_tasks()
    assert task.state == TaskState.SUCCEEDED
    # The task is announced from start to end, although nobody waited for it.
    announced = [
        event.event_type
        for event in harness.events.events
        if event.event_type in (EventType.AGENT_TASKED, EventType.AGENT_TASK_COMPLETED)
    ]
    assert announced == [EventType.AGENT_TASKED, EventType.AGENT_TASK_COMPLETED]


async def test_a_task_that_cannot_be_recorded_is_not_run(harness, agent, monkeypatch):
    class _Tracked(ParkedCapability):
        name = "tracked"
        instances = []

    with monkeypatch.context() as patch:
        _fail_first_calls(patch, harness.tasks_database, "create_task", 1)
        with pytest.raises(TasksDatabaseError):
            await harness.task(agent, _Tracked)

    assert _Tracked.instances == []
    assert await harness.tasks_service.get_all_tasks() == []
    assert harness.events.events_of_type(EventType.AGENT_TASKED) == []
    # Nothing of it is left in the way of the next task.
    task, capability = await harness.submit(agent)
    message = input_message(task, n=1)
    await capability.outbox.put(message)
    outboxes = harness.outboxes(agent)
    assert await outboxes.get_next_task_message_sequential(timeout=0) == message


async def test_cancelling_execution_during_create_task_settles_submitter_and_cleans_up(
    harness, agent, monkeypatch
):
    paused, resume = _pause(
        monkeypatch=monkeypatch,
        target=harness.tasks_database,
        name="create_task",
    )
    submission = asyncio.create_task(
        harness.task(agent=agent, capability=ParkedCapability)
    )
    await paused.wait()

    # No public API cancels an individual execution task directly; grab it to simulate
    # shutdown cancellation landing mid-creation.
    [execution_run] = list(harness.task_execution_service._execution_runs)
    execution_run.cancel()
    resume.set()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(submission, timeout=1)
    await asyncio.wait({execution_run}, timeout=1)

    assert not harness.task_execution_service._executions
    assert not harness.outboxes(agent=agent)._outboxes
    assert await harness.tasks_service.get_all_tasks() == []


# Even when shutdown cancels a newly scheduled execution before its coroutine takes a
# single step, the submitter settles and no empty outbox is left blocking readers.
async def test_cancelling_execution_before_it_starts_settles_submitter_and_unblocks_readers(
    harness, agent
):
    harness.offer(capability=ParkedCapability)
    outboxes = harness.outboxes(agent=agent)
    sequential_reader = asyncio.create_task(
        outboxes.get_next_task_message_sequential(timeout=2)
    )
    await asyncio.sleep(0)

    # Start submit_task and step it just far enough to register the execution and create
    # its task, then cancel via stop_all_tasks(timeout=0) before `_run` begins executing.
    submission = asyncio.create_task(
        harness.task_execution_service.submit_task(
            agent=agent, command=ParkedCapability.name, arguments={}
        )
    )
    # Drive the submitter coroutine synchronously until it awaits wait_until_created().
    while not harness.task_execution_service._execution_runs:
        await asyncio.sleep(0)
    # Cancel before letting the newly created execution_run take its first step.
    [execution_run] = list(harness.task_execution_service._execution_runs)
    execution_run.cancel()

    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(submission, timeout=1)
    await asyncio.sleep(0)

    assert not harness.task_execution_service._executions
    assert not outboxes._outboxes
    assert await harness.tasks_service.get_all_tasks() == []

    # A sequential reader that was already waiting still receives the next task's message.
    next_task, next_capability = await harness.submit(agent=agent)
    expected = input_message(task=next_task, payload="after-cancelled-start")
    await next_capability.outbox.put(task_message=expected)
    assert await asyncio.wait_for(sequential_reader, timeout=1) == expected


# --- database failures ---


# Retried a few times in quick succession, then at a longer interval for as long as it
# takes: the result of a finished task is kept across a short and a long outage and is
# never replaced with a synthetic ERRORED outcome.
@pytest.mark.parametrize("failures", [2, 6], ids=["short-outage", "long-outage"])
async def test_a_database_outage_never_strands_a_finished_task(
    harness: AgentHarness, agent, monkeypatch, quick_save_retries, failures
):
    _fail_first_calls(monkeypatch, harness.tasks_database, "complete_task", failures)
    task, capability = await harness.submit(agent, _FinishesWhenTold)
    await harness.launch(agent, task, capability)
    capability.finish.set()

    completed = await harness.wait_for_terminal(task.task_id)

    assert completed.state == TaskState.SUCCEEDED
    await harness.wait_for_completions()
    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)


@pytest.mark.parametrize(
    "outcome",
    [
        Success(message="done", data={"value": float("nan")}),
        Success(message={"unexpected": "object"}),  # ty: ignore[invalid-argument-type]
    ],
    ids=["non-json-data", "non-string-message"],
)
async def test_a_result_that_cannot_be_saved_ends_its_task_as_errored(
    harness: AgentHarness, agent, outcome
):
    class _LaunchesThenReturnsInvalid(ParkedCapability):
        async def on_execute(self):
            await self.outbox.put(
                task_message=TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            return outcome

    # Deterministically rejected before opening a transaction: must fall back immediately
    # without sleeping and discard the uncollected launch so the agent never starts an
    # errored task.
    async with asyncio.timeout(0.4):
        task, _ = await harness.submit(
            agent=agent, capability=_LaunchesThenReturnsInvalid
        )
        errored = await harness.wait_for_terminal(task_id=task.task_id)

    assert errored.state == TaskState.ERRORED
    assert errored.datetime_started is None
    outboxes = harness.outboxes(agent=agent)
    assert await outboxes.get_next_task_message_any(timeout=0) is None
    assert task.task_id not in outboxes._outboxes
    await harness.wait_for_completions()


@pytest.mark.parametrize("removal", ["deregister", "delete"])
async def test_an_agent_can_be_removed_during_a_database_outage(
    harness: AgentHarness, monkeypatch, quick_save_retries, removal
):
    agent = harness.register_agent()
    task, capability = await harness.submit(agent)
    await harness.launch(agent, task, capability)
    _fail_first_calls(monkeypatch, harness.tasks_database, "complete_task", 5)

    remove = getattr(harness.agents_service, f"{removal}_agent_by_agent_id")
    await remove(agent_id=agent.agent_id)

    with pytest.raises(AgentNotFoundError):
        harness.agents_service.get_agent_by_agent_id(agent_id=agent.agent_id)
    errored = await harness.wait_for_terminal(task.task_id)
    assert errored.state == TaskState.ERRORED
    assert agent.name not in errored.error.message
    await harness.wait_for_completions()


async def test_a_message_whose_delivery_fails_is_delivered_on_the_next_poll(
    harness: AgentHarness, agent, monkeypatch
):
    task, capability = await harness.submit(agent=agent, capability=_FinishesWhenTold)
    launch = TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
    live_input = input_message(task=task, payload="while-running")
    trailing = input_message(task=task, payload="after-finish")
    await capability.outbox.put(task_message=launch)
    await capability.outbox.put(task_message=live_input)
    await capability.outbox.put(task_message=trailing)
    outboxes = harness.outboxes(agent=agent)

    with monkeypatch.context() as patch:
        _fail_first_calls(
            monkeypatch=patch,
            target=harness.tasks_database,
            name="mark_running",
            failures=1,
        )
        with pytest.raises(TasksDatabaseError):
            await outboxes.get_next_task_message_sequential(timeout=0)

    assert await outboxes.get_next_task_message_sequential(timeout=0) == launch
    # Input delivery on a live outbox requires zero SQL lookups.
    with monkeypatch.context() as patch:
        _fail_first_calls(
            monkeypatch=patch,
            target=harness.tasks_database,
            name="get_task_by_task_id",
            failures=10,
        )
        assert await outboxes.get_next_task_message_sequential(timeout=0) == live_input

    # Once the capability finishes and shuts down its outbox, trailing delivery verifies
    # the task was not deleted; a transient DB error leaves the message for the next poll.
    capability.finish.set()
    await harness.wait_for_terminal(task_id=task.task_id)
    with monkeypatch.context() as patch:
        _fail_first_calls(
            monkeypatch=patch,
            target=harness.tasks_database,
            name="get_task_by_task_id",
            failures=1,
        )
        with pytest.raises(TasksDatabaseError):
            await outboxes.get_next_task_message_sequential(timeout=0)
    assert await outboxes.get_next_task_message_sequential(timeout=0) == trailing


async def test_drain_task_messages_by_task_id_validates_task_only_once(
    harness: AgentHarness, agent, monkeypatch
):
    task, capability = await harness.submit(agent=agent)
    messages = [
        input_message(task=task, index=1),
        input_message(task=task, index=2),
        input_message(task=task, index=3),
    ]
    for message in messages:
        await capability.outbox.put(task_message=message)

    generator = harness.outboxes(agent=agent).drain_task_messages_by_task_id(
        task_id=task.task_id
    )
    try:
        assert await asyncio.wait_for(anext(generator), timeout=1) == messages[0]
        # Subsequent yields from the live outbox must not query SQL again.
        with monkeypatch.context() as patch:
            _fail_first_calls(
                monkeypatch=patch,
                target=harness.tasks_database,
                name="get_task_by_task_id",
                failures=10,
            )
            assert await asyncio.wait_for(anext(generator), timeout=1) == messages[1]
            assert await asyncio.wait_for(anext(generator), timeout=1) == messages[2]
    finally:
        await generator.aclose()


async def test_a_slow_completion_event_handler_does_not_pin_the_execution(
    harness: AgentHarness, agent, monkeypatch
):
    entered, release = asyncio.Event(), asyncio.Event()
    original_trigger = harness.events.trigger_event

    async def _slow_completion(event_type, message, data):
        if event_type is EventType.AGENT_TASK_COMPLETED:
            entered.set()
            await release.wait()
        return await original_trigger(event_type=event_type, message=message, data=data)

    monkeypatch.setattr(harness.events, "trigger_event", _slow_completion)
    task, _ = await harness.submit(
        agent=agent,
        capability=_ReturningCapability,
        outcome=Success(message="done"),
    )
    await asyncio.wait_for(entered.wait(), timeout=2)

    # While the completion handler is still blocked, the execution is already gone and
    # cancel_task immediately reports the task as finished.
    assert task.task_id not in harness.task_execution_service._executions
    with pytest.raises(TaskNotCancellableError):
        await harness.task_execution_service.cancel_task(task_id=task.task_id)

    release.set()
    await harness.wait_for_completions()


async def test_deleting_a_task_as_soon_as_it_finishes_keeps_its_completion_event(
    harness: AgentHarness, agent, monkeypatch
):
    paused, resume = _pause(monkeypatch, harness.tasks_service, "get_event_log_page")
    task, _ = await harness.submit(
        agent, _ReturningCapability, outcome=Success(message="done")
    )
    await asyncio.wait_for(paused.wait(), timeout=2)

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)
    resume.set()

    await harness.wait_for_completions()


# The completion announcement is the one step that runs after the outcome is saved, so a
# failure in it is logged as a defect and changes nothing about the task.
async def test_a_failed_completion_announcement_is_logged_and_keeps_the_outcome(
    harness: AgentHarness, agent, monkeypatch
):
    original_trigger = harness.events.trigger_event

    async def _failing_trigger(event_type, message, data):
        if event_type is EventType.AGENT_TASK_COMPLETED:
            # EventsService collects handler failures into an ExceptionGroup.
            raise ExceptionGroup("handlers failed", [ValueError("a handler broke")])
        return await original_trigger(event_type=event_type, message=message, data=data)

    monkeypatch.setattr(harness.events, "trigger_event", _failing_trigger)
    captured: list[str] = []
    sink_id = logger.add(lambda message: captured.append(str(message)), level="ERROR")
    try:
        task, _ = await harness.submit(
            agent, _ReturningCapability, outcome=Success(message="done")
        )
        terminal = await harness.wait_for_terminal(task.task_id)
        for _ in range(50):
            if captured:
                break
            await asyncio.sleep(0.01)
    finally:
        logger.remove(sink_id)

    # The task still finished; only its announcement failed.
    assert terminal.state == TaskState.SUCCEEDED
    assert any("a handler broke" in line for line in captured)


# A capability that ignores its cancellation and keeps running past the grace period can
# raise later. The task has already ended, so its late error changes nothing, but it is
# still reported.
async def test_a_late_error_from_a_stopped_capability_is_logged(
    harness: AgentHarness, monkeypatch
):
    monkeypatch.setattr(task_execution, "_STOP_GRACE_PERIOD", 0.02)
    release = asyncio.Event()
    logged = asyncio.Event()

    # Runs past the grace period: it swallows its cancellation and keeps going until the
    # test releases it, then raises long after its task has ended.
    class _RaisesLongAfterStopped(ParkedCapability):
        name = "raises_long_after_stopped"

        async def on_execute(self):
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
            raise ValueError("failed late")

    # The end of the task is logged as an error too, so wait for this one.
    sink_id = logger.add(
        lambda message: logged.set() if "failed late" in message else None,
        level="ERROR",
    )
    agent = harness.register_agent()
    try:
        task, _ = await harness.submit(agent, _RaisesLongAfterStopped)
        await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)
        errored = await harness.wait_for_terminal(task.task_id)
        # Only now, well after the task ended, does the capability raise.
        release.set()
        await asyncio.wait_for(logged.wait(), timeout=2)
    finally:
        release.set()
        logger.remove(sink_id)

    assert errored.state == TaskState.ERRORED


# --- everything at once ---


# Whatever order things happen in, once every agent is gone every task has ended, and each
# one was announced exactly once.
@pytest.mark.parametrize("seed", range(8))
async def test_no_sequence_of_events_leaves_a_task_unfinished(
    harness: AgentHarness, monkeypatch, quick_save_retries, seed
):
    rng = random.Random(seed)
    for name in ("complete_task", "mark_running"):
        original = getattr(harness.tasks_database, name)

        async def _unreliable(*args, _original=original, **kwargs):
            await asyncio.sleep(0)
            if rng.random() < 0.3:
                raise BaseDatabaseError(message="database unavailable")
            return await _original(*args, **kwargs)

        monkeypatch.setattr(harness.tasks_database, name, _unreliable)

    class _SendsAndFinishes(_FinishesWhenTold):
        name = "sends_and_finishes"
        instances = []

        async def on_execute(self):
            await self.outbox.put(
                TaskLaunchMessageModel(
                    task_id=self.task.task_id, command=self.task.command
                )
            )
            return await super().on_execute()

    submitted = []
    agents = [harness.register_agent() for _ in range(3)]
    for _ in range(60):
        action = rng.choice(["submit", "submit", "collect", "finish", "wait", "remove"])
        if action == "submit" and agents:
            submitted.append(
                asyncio.create_task(harness.task(rng.choice(agents), _SendsAndFinishes))
            )
        elif action == "collect" and agents:
            try:
                await harness.outboxes(
                    rng.choice(agents)
                ).get_next_task_message_sequential(timeout=0)
            except TasksDatabaseError:
                pass
        elif action == "finish" and _SendsAndFinishes.instances:
            rng.choice(_SendsAndFinishes.instances).finish.set()
        elif action == "remove" and rng.random() < 0.2 and agents:
            removed = agents.pop(rng.randrange(len(agents)))
            await harness.agents_service.delete_agent_by_agent_id(
                agent_id=removed.agent_id
            )
        await asyncio.sleep(0)
    results = await asyncio.gather(*submitted, return_exceptions=True)
    for agent in agents:
        await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)

    tasks = [result for result in results if not isinstance(result, Exception)]
    assert all(
        isinstance(result, AgentNotFoundError)
        for result in results
        if isinstance(result, Exception)
    )
    for task in tasks:
        await harness.wait_for_terminal(task.task_id)
    await harness.wait_for_completions(len(tasks))
    assert not await wait_for_background_tasks(timeout=2)
    announced = harness.events.events_of_type(EventType.AGENT_TASK_COMPLETED)
    assert Counter(event.data["task"]["task_id"] for event in announced) == Counter(
        str(task.task_id) for task in tasks
    )
