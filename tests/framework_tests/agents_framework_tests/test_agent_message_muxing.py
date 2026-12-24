import asyncio
import gc
import weakref

import pytest

from consortium.api.models.enums import TaskState
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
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
from consortium.server.exceptions.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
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


def _read(
    harness: AgentHarness, agent: Agent, mode: str, task=None, timeout: float | None = 0
):
    if mode == "by_id":
        return harness.outboxes(agent).get_next_task_message_by_task_id(
            task_id=task.task_id, timeout=timeout
        )
    if mode == "sequential":
        return harness.outboxes(agent).get_next_task_message_sequential(timeout=timeout)
    return harness.outboxes(agent).get_next_task_message_any(timeout=timeout)


def _drain(harness: AgentHarness, agent: Agent, mode: str, task):
    if mode == "by_id":
        return harness.outboxes(agent).drain_task_messages_by_task_id(
            task_id=task.task_id
        )
    if mode == "sequential":
        return harness.outboxes(agent).drain_task_messages_sequential()
    return harness.outboxes(agent).drain_task_messages_any()


_MODES = ["by_id", "sequential", "any"]


# --- reading ---


@pytest.mark.parametrize("mode", _MODES)
async def test_read_returns_a_buffered_message(harness, agent, mode):
    task, capability = await harness.submit(agent)
    message = input_message(task, n=1)
    await capability.outbox.put(message)

    assert await _read(harness, agent, mode, task) == message


# An open but empty outbox is a transient miss: None, distinct from END_OF_STREAM.
@pytest.mark.parametrize("mode", _MODES)
async def test_read_returns_none_when_nothing_is_buffered(harness, agent, mode):
    task, _ = await harness.submit(agent)

    assert await _read(harness, agent, mode, task) is None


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

    assert (
        await asyncio.wait_for(_read(harness, agent, mode, timeout=timeout), 1)
        == message
    )


async def test_read_by_id_reports_end_of_stream_for_an_exhausted_outbox(harness, agent):
    task, capability = await harness.submit(agent)
    await capability.outbox.shutdown()

    assert await _read(harness, agent, "by_id", task) is END_OF_STREAM
    # The exhausted outbox is dropped, and later reads keep reporting end of stream.
    assert await _read(harness, agent, "by_id", task) is END_OF_STREAM


@pytest.mark.parametrize("mode", _MODES)
async def test_drain_yields_buffered_messages_in_order(harness, agent, mode):
    task, capability = await harness.submit(agent)
    first = input_message(task, n=1)
    second = input_message(task, n=2)
    await capability.outbox.put(first)
    await capability.outbox.put(second)
    await capability.outbox.shutdown()

    generator = _drain(harness, agent, mode, task)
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

    result = await _read(harness, agent, "by_id", task)

    # The QUEUED -> RUNNING transition is driven by an isinstance check on what the
    # outbox returns, so the decode has to hand back a real launch model, not a dict.
    assert isinstance(result, TaskLaunchMessageModel)
    assert result == launch
    refreshed = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
    assert refreshed.state == TaskState.RUNNING
    assert refreshed.datetime_started is not None


# --- results ---


# A result only reaches a capability whose agent has collected the launch message and that
# has not finished. Anything else is a late or misaddressed result, is dropped, and
# reports False.
async def test_output_only_reaches_a_task_its_own_agent_is_running(harness):
    first_agent = harness.register_agent()
    second_agent = harness.register_agent()
    queued_task, queued = await harness.submit(first_agent)
    running_task, running = await harness.submit(first_agent, _GatedCapability)
    await harness.launch(first_agent, running_task, running)
    cancelled_task, cancelled = await harness.submit(first_agent, _GatedCapability)
    await harness.launch(first_agent, cancelled_task, cancelled)
    await harness.task_execution_service.cancel_task(task_id=cancelled_task.task_id)
    await harness.wait_for_terminal(cancelled_task.task_id)

    async def _dispatch(agent, task):
        message = TaskOutputMessageModel(task_id=task.task_id, success=True)
        delivered = await harness.agents_service.dispatch_task_output_message(
            agent_id=agent.agent_id, task_output_message=message
        )
        return delivered, message

    assert (await _dispatch(first_agent, queued_task))[0] is False
    assert (await _dispatch(second_agent, running_task))[0] is False
    assert (await _dispatch(first_agent, cancelled_task))[0] is False
    for capability in (queued, running):
        with pytest.raises(TimeoutError):
            await capability.inbox.get(timeout=0)

    delivered, message = await _dispatch(first_agent, running_task)
    assert delivered is True
    assert await running.inbox.get(timeout=0) == message

    await _complete(harness, running)
    assert (await _dispatch(first_agent, running_task))[0] is False
    assert await running.inbox.get(timeout=0) is END_OF_STREAM


# --- deletion ---


async def test_deleting_a_terminal_task_discards_its_buffered_output(harness, agent):
    task, capability = await harness.submit(agent, _GatedCapability)
    await _complete(harness, capability, input_message(task, n=1))

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert await _read(harness, agent, "any") is None
    with pytest.raises(AgentTaskNotFoundError):
        await _read(harness, agent, "by_id", task)


# A message already selected when its task is deleted belongs to a task that no longer
# exists, so it is never handed out: the by-id reader sees end of stream and the any
# muxer moves on to the next task.
@pytest.mark.parametrize(("mode", "lookups_before"), [("by_id", 1), ("any", 0)])
async def test_a_message_selected_before_its_task_is_deleted_is_not_returned(
    harness, agent, monkeypatch, mode, lookups_before
):
    task, capability = await harness.submit(agent, _GatedCapability)
    await _complete(harness, capability, input_message(task, n=1))
    other_task, other = await harness.submit(agent)
    other_message = input_message(other_task, n=2)
    await other.outbox.put(other_message)

    # Holds the reader between selecting a message and confirming its delivery, so the
    # deletion lands in exactly that window. Reading by ID looks the task up once first.
    message_selected = asyncio.Event()
    resume_reader = asyncio.Event()
    find_task = harness.tasks_database.get_task_by_task_id
    lookups = 0

    async def _pausing_find_task(**kwargs):
        nonlocal lookups
        lookups += 1
        if lookups == lookups_before + 1:
            message_selected.set()
            await resume_reader.wait()
        return await find_task(**kwargs)

    monkeypatch.setattr(
        harness.tasks_database, "get_task_by_task_id", _pausing_find_task
    )
    reader = asyncio.create_task(_read(harness, agent, mode, task, timeout=None))
    await asyncio.wait_for(message_selected.wait(), timeout=1)

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)
    resume_reader.set()

    expected = END_OF_STREAM if mode == "by_id" else other_message
    assert await asyncio.wait_for(reader, timeout=1) == expected


# --- submitting ---


def _capability(name: str, **attributes) -> type:
    def _construct(self, agent, task):
        type(self).constructed = True
        if attributes.get("init_raises"):
            raise attributes["init_raises"]

    return type(
        name,
        (),
        {
            "to_json": classmethod(lambda cls: {"name": cls.name}),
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
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command=command, arguments=arguments
        )

    assert arguments == {}
    assert await harness.tasks_service.get_all_tasks() == []
    assert await harness.outboxes(agent).get_next_task_message_any(timeout=0) is None
    if capability is not None:
        assert not capability.constructed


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
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command=capability.name, arguments={}
        )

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
        await harness.agents_service.task_agent_by_agent_id(
            agent_id=agent.agent_id, command=capability.name, arguments={"port": 22}
        )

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
    task = await harness.agents_service.task_agent_by_agent_id(
        agent_id=agent.agent_id, command=capability.name, arguments=given
    )
    assert task.arguments == {"hosts": ["b", "added"]}
    assert given == {"hosts": ["b"]}


# --- agent teardown ---


# Removing an agent, whether it left (deregister) or an operator deleted it, keeps every
# task record: unfinished tasks become ERRORED and finished ones keep their outcome. What
# was waiting for the agent is dropped, and whoever was reading it is told so.
@pytest.mark.parametrize("removal", ["deregister", "delete"])
async def test_agent_removal_keeps_records_and_drops_waiting_messages(
    harness: AgentHarness, removal: str
):
    agent = harness.register_agent()
    finished_task, finished = await harness.submit(agent, _GatedCapability)
    await _complete(harness, finished, input_message(finished_task, buffered=True))
    unfinished_task, _ = await harness.submit(agent)
    outboxes = harness.outboxes(agent)
    reader = asyncio.create_task(
        outboxes.get_next_task_message_by_task_id(task_id=unfinished_task.task_id)
    )
    await asyncio.sleep(0)

    remove = getattr(harness.agents_service, f"{removal}_agent_by_agent_id")
    await remove(agent_id=agent.agent_id)

    assert await outboxes.get_next_task_message_any(timeout=0) is END_OF_STREAM
    errored = await harness.wait_for_terminal(unfinished_task.task_id)
    assert errored.state == TaskState.ERRORED
    kept = await harness.tasks_service.get_task_by_task_id(
        task_id=finished_task.task_id
    )
    assert kept.state == TaskState.SUCCEEDED
    assert await asyncio.wait_for(reader, timeout=1) is END_OF_STREAM


# Such as a listener that holds a connection open per agent. Without this it would never
# learn that the agent is gone.
@pytest.mark.parametrize("mode", ["sequential", "any"])
async def test_removing_an_agent_ends_a_read_waiting_for_its_next_task(
    harness: AgentHarness, mode: str
):
    agent = harness.register_agent()
    service = harness.agents_service
    read = asyncio.create_task(
        getattr(service, f"get_next_task_message_{mode}")(agent_id=agent.agent_id)
    )

    async def _drain_all():
        drain = getattr(service, f"drain_task_messages_{mode}")
        return [message async for message in drain(agent_id=agent.agent_id)]

    drain = asyncio.create_task(_drain_all())
    await asyncio.sleep(0.05)
    assert not read.done()
    assert not drain.done()

    await service.delete_agent_by_agent_id(agent_id=agent.agent_id)

    with pytest.raises(AgentNotFoundError):
        await asyncio.wait_for(read, timeout=1)
    assert await asyncio.wait_for(drain, timeout=1) == []


async def test_a_removed_agent_is_not_retained_by_its_surviving_task_record(
    harness: AgentHarness,
):
    agent = harness.register_agent()
    task, capability = await harness.submit(agent, _GatedCapability)
    await _complete(harness, capability, input_message(task, buffered=True))
    agent_reference = weakref.ref(agent)

    await harness.agents_service.deregister_agent_by_agent_id(agent_id=agent.agent_id)
    del agent, capability
    await harness.wait_for_completions()
    gc.collect()

    reloaded = await harness.tasks_service.find_task(task_id=task.task_id)
    assert reloaded is not None
    assert reloaded.task_id == task.task_id
    assert agent_reference() is None
