import asyncio
import gc
import weakref

import pytest

from consortium.api.models.enums import TaskState
from consortium.framework.agents._task_messages_queue import (
    END_OF_STREAM,
    TaskMessagesQueue,
)
from consortium.framework.agents.agent_message_models import (
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.options import ListValueOption, SingleValueOption
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError,
)
from consortium.server.exceptions.object_exceptions.agent_object_exceptions import (
    AgentCapabilityNotFoundError,
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
    AgentTaskNotFoundError,
    MissingRequiredAgentCapabilityOptionError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotDeletableError,
)
from consortium.server.objects.agent_objects import Agent
from tests.framework_tests.agents_framework_tests.conftest import (
    AgentHarness,
    ParkedCapability,
    input_message,
)

pytestmark = pytest.mark.anyio


# A capability that runs until the test releases it, then completes normally. Anything it
# was told to buffer is put on its outbox first, so the task ends SUCCEEDED with output
# still waiting to be drained.
class _GatedCapability(ParkedCapability):
    name = "gated"

    def __init__(self, agent, task):
        super().__init__(agent, task)
        self.release = asyncio.Event()
        self.buffered: list = []

    async def on_execute(self):
        await self.release.wait()
        for message in self.buffered:
            await self.outbox.put(message)


async def _complete(
    harness: AgentHarness,
    capability: _GatedCapability,
    *buffered,
) -> None:
    capability.buffered.extend(buffered)
    capability.release.set()
    completed = await harness.wait_for_terminal(capability.task.task_id)
    assert completed.state == TaskState.SUCCEEDED


def _read(agent: Agent, mode: str, task=None, timeout: float | None = 0):
    if mode == "by_id":
        return agent.get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=timeout
        )
    if mode == "sequential":
        return agent.get_next_task_message_sequential(timeout=timeout)
    return agent.get_next_task_message_any(timeout=timeout)


def _drain(agent: Agent, mode: str, task):
    if mode == "by_id":
        return agent.drain_task_messages_by_task_id(task_id=task.task_id)
    if mode == "sequential":
        return agent.drain_task_messages_sequential()
    return agent.drain_task_messages_any()


_MODES = ["by_id", "sequential", "any"]


# --- reading ---


@pytest.mark.parametrize("mode", _MODES)
async def test_read_returns_a_buffered_message(harness, agent, mode):
    task, capability = await harness.submit(agent)
    message = input_message(task, n=1)
    await capability.outbox.put(message)

    assert await _read(agent, mode, task) == message


# An open but empty outbox is a transient miss: None, distinct from END_OF_STREAM.
@pytest.mark.parametrize("mode", _MODES)
async def test_read_returns_none_when_nothing_is_buffered(harness, agent, mode):
    task, _ = await harness.submit(agent)

    assert await _read(agent, mode, task) is None


# The muxers advance past an exhausted outbox and never surface END_OF_STREAM. A zero
# timeout must still poll (and skip an instantly exhausted outbox) rather than
# short-circuit to None before reading anything.
@pytest.mark.parametrize(
    ("mode", "timeout"),
    [("sequential", 0), ("sequential", None), ("any", 0), ("any", None)],
)
async def test_muxers_advance_past_an_exhausted_outbox(harness, agent, mode, timeout):
    _, first = await harness.submit(agent)
    second_task, second = await harness.submit(agent)
    await first.outbox.shutdown()
    message = input_message(second_task, n=1)
    await second.outbox.put(message)

    assert await asyncio.wait_for(_read(agent, mode, timeout=timeout), 1) == message


async def test_read_by_id_reports_end_of_stream_for_an_exhausted_outbox(harness, agent):
    task, capability = await harness.submit(agent)
    await capability.outbox.shutdown()

    assert await _read(agent, "by_id", task) is END_OF_STREAM
    # The exhausted outbox is dropped, and later reads keep reporting end of stream.
    assert await _read(agent, "by_id", task) is END_OF_STREAM


@pytest.mark.parametrize("mode", _MODES)
async def test_drain_yields_buffered_messages_in_order(harness, agent, mode):
    task, capability = await harness.submit(agent)
    first = input_message(task, n=1)
    second = input_message(task, n=2)
    await capability.outbox.put(first)
    await capability.outbox.put(second)
    await capability.outbox.shutdown()

    generator = _drain(agent, mode, task)
    try:
        collected = [
            await asyncio.wait_for(anext(generator), timeout=1) for _ in range(2)
        ]
        if mode == "by_id":
            # Draining one task ends with its stream; the muxers wait for new tasks.
            assert [message async for message in generator] == []
    finally:
        await generator.aclose()

    assert collected == [first, second]


async def test_reading_a_launch_message_transitions_the_task_to_running(harness, agent):
    task, capability = await harness.submit(agent)
    launch = TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
    await capability.outbox.put(launch)
    assert task.state == TaskState.QUEUED

    result = await _read(agent, "by_id", task)

    # The QUEUED -> RUNNING transition is driven by an isinstance check on what the
    # outbox returns, so the decode has to hand back a real launch model, not a dict.
    assert isinstance(result, TaskLaunchMessageModel)
    assert result == launch
    refreshed = await agent.get_task_by_task_id(task_id=task.task_id)
    assert refreshed.state == TaskState.RUNNING
    assert refreshed.datetime_started is not None


# --- registry ownership ---


async def test_task_getters_are_owner_and_state_scoped(harness):
    first_agent = harness.register_agent()
    second_agent = harness.register_agent()
    queued_task, _ = await harness.submit(first_agent)
    running_task, running = await harness.submit(first_agent)
    await harness.launch(first_agent, running_task, running)
    running_snapshot = await first_agent.get_task_by_task_id(
        task_id=running_task.task_id
    )
    other_task, _ = await harness.submit(second_agent)

    assert await first_agent.get_all_tasks() == [queued_task, running_snapshot]
    assert await first_agent.get_all_queued_tasks() == [queued_task]
    assert await first_agent.get_all_running_tasks() == [running_snapshot]
    assert (
        await first_agent.get_task_by_task_id(task_id=str(queued_task.task_id).upper())
        == queued_task
    )
    with pytest.raises(AgentTaskNotFoundError):
        await first_agent.get_task_by_task_id(task_id=other_task.task_id)
    with pytest.raises(AgentTaskNotFoundError):
        await first_agent.delete_task_by_task_id(task_id=other_task.task_id)


async def test_output_dispatch_rejects_deleted_wrong_owner_and_non_running_tasks(
    harness,
):
    first_agent = harness.register_agent()
    second_agent = harness.register_agent()
    queued_task, _ = await harness.submit(first_agent)
    other_task, other = await harness.submit(second_agent)
    await harness.launch(second_agent, other_task, other)

    for task in (queued_task, other_task):
        assert not await first_agent.dispatch_task_output_message(
            TaskOutputMessageModel(task_id=task.task_id, success=True)
        )

    await first_agent.delete_task_by_task_id(task_id=queued_task.task_id)
    assert not await first_agent.dispatch_task_output_message(
        TaskOutputMessageModel(task_id=queued_task.task_id, success=True)
    )


# --- deletion ---


async def test_deleting_a_queued_task_cancels_its_capability_and_ends_its_queues(
    harness, agent
):
    task, capability = await harness.submit(agent)

    await agent.delete_task_by_task_id(task_id=task.task_id)
    await asyncio.sleep(0)

    with pytest.raises(AgentTaskNotFoundError):
        await agent.get_task_by_task_id(task_id=task.task_id)
    assert capability.cancelled
    assert await capability.inbox.get(timeout=0) is END_OF_STREAM
    assert await capability.outbox.get(timeout=0) is END_OF_STREAM


async def test_deleting_a_terminal_task_discards_its_buffered_output(harness, agent):
    task, capability = await harness.submit(agent, _GatedCapability)
    await _complete(harness, capability, input_message(task, n=1))

    await agent.delete_task_by_task_id(task_id=task.task_id)

    assert await capability.outbox.get(timeout=0) is END_OF_STREAM


# RUNNING is the single rejected state, which is what lets queued and terminal deletion
# share one method: their union is everything else.
async def test_deletion_rejects_a_running_task_but_allows_every_other_state(
    harness, agent
):
    running_task, running = await harness.submit(agent, _GatedCapability)
    await harness.launch(agent, running_task, running)

    with pytest.raises(TaskNotDeletableError):
        await agent.delete_task_by_task_id(task_id=running_task.task_id)
    reloaded_running = await agent.get_task_by_task_id(task_id=running_task.task_id)
    assert reloaded_running.task_id == running_task.task_id
    assert reloaded_running.state == TaskState.RUNNING

    queued_task, _ = await harness.submit(agent)
    await agent.delete_task_by_task_id(task_id=queued_task.task_id)

    await _complete(harness, running)
    await agent.delete_task_by_task_id(task_id=running_task.task_id)

    assert await agent.get_all_tasks() == []


async def test_reader_parked_on_a_deleted_task_wakes_with_end_of_stream(harness, agent):
    task, _ = await harness.submit(agent)
    reader = asyncio.create_task(_read(agent, "by_id", task, timeout=None))
    await asyncio.sleep(0)

    await agent.delete_task_by_task_id(task_id=task.task_id)

    assert await asyncio.wait_for(reader, timeout=1) is END_OF_STREAM


async def test_sequential_muxer_advances_when_its_selected_task_is_deleted(
    harness, agent
):
    first_task, _ = await harness.submit(agent)
    second_task, second = await harness.submit(agent)
    message = input_message(second_task, n=2)
    await second.outbox.put(message)
    reader = asyncio.create_task(_read(agent, "sequential", timeout=None))
    await asyncio.sleep(0)

    await agent.delete_task_by_task_id(task_id=first_task.task_id)

    assert await asyncio.wait_for(reader, timeout=1) == message


# An outbox that holds the reader between selecting a message and confirming its
# delivery, so a deletion can land in exactly that window.
class _PausingTaskMessagesQueue(TaskMessagesQueue):
    def __init__(self, queue_activity_notifier: asyncio.Condition):
        super().__init__(queue_activity_notifier=queue_activity_notifier)
        self.message_selected = asyncio.Event()
        self.resume_reader = asyncio.Event()

    async def get(self, timeout, before_dequeue):
        async def _pause_then_confirm(message):
            self.message_selected.set()
            await self.resume_reader.wait()
            await before_dequeue(message)

        return await super().get(timeout=timeout, before_dequeue=_pause_then_confirm)


# A message already selected when its task is deleted belongs to a task that no longer
# exists, so it is never handed out: the by-id reader sees end of stream and the any
# muxer moves on to the next task.
@pytest.mark.parametrize("mode", ["by_id", "any"])
async def test_a_message_selected_before_its_task_is_deleted_is_not_returned(
    harness, agent, mode
):
    task, capability = await harness.submit(
        agent, outbox_class=_PausingTaskMessagesQueue
    )
    await capability.outbox.put(input_message(task, n=1))
    other_task, other = await harness.submit(agent)
    other_message = input_message(other_task, n=2)
    await other.outbox.put(other_message)
    reader = asyncio.create_task(_read(agent, mode, task, timeout=None))
    await asyncio.wait_for(capability.outbox.message_selected.wait(), timeout=1)

    # Deletion removes the record, then waits for the reader to let go of the outbox
    # before shutting it down.
    deletion = asyncio.create_task(agent.delete_task_by_task_id(task_id=task.task_id))
    while await harness.tasks_service.find_task(task_id=task.task_id) is not None:
        await asyncio.sleep(0)
    capability.outbox.resume_reader.set()
    await deletion

    expected = END_OF_STREAM if mode == "by_id" else other_message
    assert await asyncio.wait_for(reader, timeout=1) == expected


# --- submit_task ---


def _capability(name: str, **attributes) -> type:
    def _construct(self, agent, task):
        type(self).constructed = True
        if attributes.get("init_raises"):
            raise attributes["init_raises"]

    return type(
        name,
        (),
        {
            "name": name,
            "options": attributes.get("options", {}),
            "validating_function": attributes.get("validating_function"),
            "constructed": False,
            "__init__": _construct,
        },
    )


def _raising(exc: Exception):
    def _validate(_arguments):
        raise exc

    return staticmethod(_validate)


# A rejected tasking was never queued, so it leaves nothing behind: no task record, no
# readable outbox, and the caller's arguments untouched (defaults resolve into a copy).
# Required options are checked before defaults are filled in, so an omitted required
# option is reported as missing rather than defaulted to None.
@pytest.mark.parametrize(
    ("capability", "error"),
    [
        (None, AgentCapabilityNotFoundError),
        (
            _capability(
                "required_option",
                options={"target": SingleValueOption(name="target", required=True)},
            ),
            MissingRequiredAgentCapabilityOptionError,
        ),
        (
            _capability(
                "deliberate_validation_failure",
                validating_function=_raising(
                    OptionValueValidationError(message="incompatible")
                ),
            ),
            AgentCapabilityValidatingFunctionError,
        ),
        (
            _capability(
                "unexpected_validation_error",
                validating_function=_raising(RuntimeError("validator crashed")),
            ),
            RuntimeError,
        ),
    ],
    ids=[
        "unknown-command",
        "missing-required-option",
        "deliberate-validation-failure",
        "unexpected-validation-error",
    ],
)
async def test_a_rejected_tasking_registers_nothing(
    harness: AgentHarness, agent: Agent, capability: type | None, error: type
):
    command = "missing" if capability is None else capability.name
    if capability is not None:
        capability.constructed = False
        harness.offer(capability)
    arguments: dict = {}

    with pytest.raises(error):
        await agent.submit_task(command=command, arguments=arguments)

    assert arguments == {}
    assert await agent.get_all_tasks() == []
    assert await agent.get_next_task_message_any(timeout=0) is None
    if capability is not None:
        assert not capability.constructed


async def test_a_capability_construction_failure_records_errored_task_without_runtime(
    harness: AgentHarness, agent: Agent
):
    capability = _capability(
        "startup_failure", init_raises=RuntimeError("startup failed")
    )
    capability.constructed = False
    harness.offer(capability)

    with pytest.raises(RuntimeError, match="startup failed"):
        await agent.submit_task(command=capability.name, arguments={})

    assert capability.constructed
    tasks = await agent.get_all_tasks()
    assert len(tasks) == 1
    assert tasks[0].state == TaskState.ERRORED
    assert tasks[0].error is not None
    assert "startup failed" in tasks[0].error.message
    assert tasks[0].datetime_completed is not None
    assert tasks[0].total_count == 1
    assert (
        harness.task_runtime_service.get_task_runtime(task_id=tasks[0].task_id) is None
    )
    assert await agent.get_next_task_message_any(timeout=0) is None


# The validating function's message and detail reach the caller (and so the API, as a
# 422) rather than being reported through a registered FAILED task.
async def test_a_validating_function_rejection_carries_its_message_and_detail(
    harness, agent
):
    capability = _capability(
        "deliberate_validation_failure",
        validating_function=_raising(
            OptionValueValidationError(
                message="The resolved arguments are incompatible.",
                detail={"reason": "incompatible"},
            )
        ),
    )
    harness.offer(capability)

    with pytest.raises(AgentCapabilityValidatingFunctionError) as exc_info:
        await agent.submit_task(command=capability.name, arguments={})

    assert capability.name in exc_info.value.message
    assert "resolved arguments are incompatible" in exc_info.value.message
    assert exc_info.value.detail == {"reason": "incompatible"}


async def test_a_rejected_option_value_carries_the_detail_of_its_validating_function(
    harness, agent
):
    def refuse(_value):
        raise OptionValueValidationError(
            message="Reserved.", detail={"allowed": [8080]}
        )

    option = SingleValueOption(
        name="port", required=True, value_type=int, validating_function=refuse
    )
    capability = _capability("scan", options={"port": option})
    harness.offer(capability)

    with pytest.raises(AgentCapabilityOptionValueValidationError) as exc_info:
        await agent.submit_task(command=capability.name, arguments={"port": 22})

    assert exc_info.value.detail == {"allowed": [8080]}


async def test_a_validating_function_cannot_change_the_default_of_an_option(
    harness, agent
):
    def add_host(arguments):
        arguments["hosts"].append("added")

    hosts = ListValueOption(
        name="hosts", required=False, default_value=["a"], value_type=str
    )
    for _ in range(2):
        task, capability = await harness.submit(
            agent=agent,
            options={"hosts": hosts},
            validating_function=staticmethod(add_host),
        )
        assert task.arguments == {"hosts": ["a", "added"]}

    given = {"hosts": ["b"]}
    task = await agent.submit_task(command=capability.name, arguments=given)
    assert task.arguments == {"hosts": ["b", "added"]}
    assert given == {"hosts": ["b"]}


# --- agent teardown ---


async def test_error_pending_tasks_keeps_records_and_releases_the_runtime(
    harness, agent
):
    task, capability = await harness.submit(agent)

    errored = await agent.error_pending_tasks(error_message="agent removed")
    assert [t.task_id for t in errored] == [task.task_id]
    assert errored[0].state == TaskState.ERRORED
    await asyncio.sleep(0)

    assert await agent.get_errored_task_by_task_id(task_id=task.task_id) == errored[0]
    assert capability.cancelled
    assert await capability.inbox.get(timeout=0) is END_OF_STREAM
    assert await capability.outbox.get(timeout=0) is END_OF_STREAM


# Removing an agent, whether it left (deregister) or an operator deleted it, keeps every
# task record: pending tasks become ERRORED and terminal ones keep their outcome. Every
# runtime is torn down, including the buffered outbox of a terminal task, since nothing
# can drain it once the agent is gone.
@pytest.mark.parametrize("removal", ["deregister", "delete"])
async def test_agent_removal_keeps_records_and_tears_down_every_runtime(
    harness: AgentHarness, removal: str
):
    agent = harness.register_agent()
    pending_task, _ = await harness.submit(agent)
    terminal_task, terminal = await harness.submit(agent, _GatedCapability)
    await _complete(harness, terminal, input_message(terminal_task, buffered=True))

    if removal == "deregister":
        await harness.agents_service.deregister_agent_by_agent_id(
            agent_id=agent.agent_id
        )
    else:
        await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)
    await asyncio.sleep(0)

    pending_reloaded = await harness.tasks_service.find_task(
        task_id=pending_task.task_id
    )
    assert pending_reloaded is not None
    assert pending_reloaded.state == TaskState.ERRORED
    terminal_reloaded = await harness.tasks_service.find_task(
        task_id=terminal_task.task_id
    )
    assert terminal_reloaded is not None
    assert terminal_reloaded.state == TaskState.SUCCEEDED
    assert await terminal.outbox.get(timeout=0) is END_OF_STREAM


async def test_a_removed_agent_is_not_retained_by_its_surviving_task_record(
    harness: AgentHarness,
):
    agent = harness.register_agent()
    task, capability = await harness.submit(agent, _GatedCapability)
    await _complete(harness, capability, input_message(task, buffered=True))
    agent_reference = weakref.ref(agent)

    await harness.agents_service.deregister_agent_by_agent_id(agent_id=agent.agent_id)
    del agent, capability
    await asyncio.sleep(0)
    gc.collect()

    reloaded = await harness.tasks_service.find_task(task_id=task.task_id)
    assert reloaded is not None
    assert reloaded.task_id == task.task_id
    assert agent_reference() is None
