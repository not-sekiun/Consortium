import asyncio

import pytest
from loguru import logger

from consortium.api.models.enums import TaskState
from consortium.framework.agents.agent_outcomes import Failure, Success
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    ParkedCapability,
    input_message,
)

pytestmark = pytest.mark.anyio


# These tests drive the real capability task handler. The handler owns every terminal
# transition for a task, so the cases that matter are the ones where something else
# (agent teardown, a record deletion) acts on the task while the handler is suspended
# inside the capability. Cancellation is the mechanism that is supposed to stop the
# handler, but asyncio cancellation is an exception thrown into the coroutine rather than
# a forcible kill, so a capability can suppress it and resume.


# Suppresses its own cancellation and reports success anyway. Without a guard the handler
# would resume and drive a terminal transition for a task that teardown has already
# errored or that no longer has a record.
class _SwallowingCapability(ParkedCapability):
    async def on_execute(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            return Success(message="swallowed the cancellation")


# Suppresses the cancellation and then fails while cleaning up, so execute() raises an
# ordinary exception and the handler's last-resort error path runs instead of the normal
# outcome path.
class _SwallowingThenRaisingCapability(ParkedCapability):
    async def on_execute(self):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            raise ValueError("cleanup blew up") from None


class _ReturningCapability(ParkedCapability):
    outcome = None

    async def on_execute(self):
        await self.outbox.put(input_message(self.task, buffered=True))
        return self.outcome


@pytest.fixture
def warnings_and_errors():
    records = []
    sink_id = logger.add(
        lambda message: records.append(message.record), level="WARNING"
    )
    yield records
    logger.remove(sink_id)


async def _settle() -> None:
    for _ in range(10):
        await asyncio.sleep(0)


# --- cancellation during agent teardown ---


# Teardown errors the task, and that outcome stands however the capability reacts to
# being cancelled: it never becomes a completion, and a capability that raises while
# cleaning up is a declined transition rather than an illegal-transition AssertionError.
# A capability that suppresses its own cancellation is an extension bug the framework
# recovers from, so it is reported in a warning naming the task.
@pytest.mark.parametrize(
    ("capability", "reported"),
    [
        (ParkedCapability, False),
        (_SwallowingCapability, True),
        (_SwallowingThenRaisingCapability, False),
    ],
    ids=["propagates", "swallows", "swallows-then-raises"],
)
async def test_teardown_outcome_survives_whatever_the_capability_does(
    harness: AgentHarness,
    agent,
    warnings_and_errors,
    capability: type[ParkedCapability],
    reported: bool,
):
    task, _ = await harness.submit(agent, capability)

    await agent.error_pending_tasks(error_message="agent removed")
    await _settle()

    reloaded = await agent.get_task_by_task_id(task_id=task.task_id)
    assert reloaded.state == TaskState.ERRORED
    assert reloaded.error is not None
    assert "agent removed" in reloaded.error.message
    assert harness.completions() == 0
    assert not any(
        "AssertionError" in record["message"] for record in warnings_and_errors
    )
    warned = any(
        record["level"].name == "WARNING" and str(task.task_id) in record["message"]
        for record in warnings_and_errors
    )
    assert warned is reported


# --- cancellation during record deletion ---


async def test_deleting_a_task_stops_a_capability_that_swallows_cancellation(
    harness, agent
):
    task, _ = await harness.submit(agent, _SwallowingCapability)

    await agent.delete_task_by_task_id(task_id=task.task_id)
    await _settle()

    # The record is gone and the capability was never announced as completed.
    assert await agent.get_all_tasks() == []
    assert harness.completions() == 0


# --- normal completion ---


# A finished capability's outcome decides the terminal state and is announced. Its
# buffered output stays drainable after completion.
@pytest.mark.parametrize(
    ("outcome", "state"),
    [
        (None, TaskState.SUCCEEDED),
        (Success(message="done"), TaskState.SUCCEEDED),
        (Failure(message="deliberate failure"), TaskState.FAILED),
    ],
    ids=["none", "success", "failure"],
)
async def test_a_completed_capability_transitions_announces_and_stays_drainable(
    harness, agent, outcome, state
):
    task, _ = await harness.submit(agent, _ReturningCapability, outcome=outcome)
    completed = await harness.wait_for_terminal(task.task_id)
    await _settle()

    assert completed.state == state
    assert completed.datetime_completed is not None
    assert harness.completions() == 1
    drained = [
        message
        async for message in agent.outboxes.drain_task_messages_by_task_id(
            task_id=task.task_id
        )
    ]
    assert drained == [input_message(task, buffered=True)]


# The handler finished and the task genuinely succeeded, so the completion is factually
# true even though the operator deleted the record immediately after.
async def test_completion_that_lands_before_a_delete_still_announces(harness, agent):
    task, _ = await harness.submit(agent, _ReturningCapability)
    await harness.wait_for_terminal(task.task_id)
    await _settle()

    await agent.delete_task_by_task_id(task_id=task.task_id)

    assert await agent.get_all_tasks() == []
    assert harness.completions() == 1


async def test_a_capability_runs_with_the_services_of_its_agent_handler(harness):
    handler_services = harness.agent_handler.services
    for agent in (harness.register_agent(), harness.register_agent()):
        _, capability = await harness.submit(agent)

        assert capability.services.events_service is handler_services.events_service
        # Its file manager attributes what it creates to the capability's own agent.
        await capability.services.agent_file_manager_service.create_artifact_file(
            content=b"artifact"
        )
        created_for = handler_services.artifacts_service.create_artifact_file
        assert created_for.await_args.kwargs["agent_id"] == agent.agent_id
