import asyncio

import pytest

from consortium.api.models.enums import EventType, TaskState
from consortium.framework.agents.agent_outcomes import Success
from consortium.framework.agents.base_agent_capability import BaseAgentCapability
from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDirection,
    ChannelInboundState,
    ChannelOutboundState,
    ChannelSpec,
)
from consortium.server.exceptions.service_exceptions.channels_service_exceptions import (
    ChannelNotFoundError,
)
from consortium.server.objects.agent_objects import Agent
from consortium.server.objects.task_objects import Task
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness
from tests.services_tests.conftest import RecordingEventsService

pytestmark = pytest.mark.anyio

# The server opens a capability's declared channels for every task it runs, binds them
# into the capability, records their IDs on the task and disposes them as the task
# record goes. These run real capabilities through `Agent.submit_task` against a real
# channels service.

_TERMINAL = {TaskState.SUCCEEDED, TaskState.FAILED, TaskState.ERRORED}


class _ShellCapability(BaseAgentCapability):
    name = "shell_cmd"
    channels = {
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT),
        ChannelSpec(
            name="stdin",
            direction=ChannelDirection.INPUT,
            content_type="application/octet-stream",
        ),
        ChannelSpec(name="tty", direction=ChannelDirection.BIDIRECTIONAL),
    }
    release: asyncio.Event

    async def on_execute(self) -> Success:
        await self.channels["stdout"].put(b"hello")
        await type(self).release.wait()
        await self.channels["stdout"].put(b"goodbye")
        return Success(message="done")


class _PlainCapability(BaseAgentCapability):
    name = "plain_cmd"

    async def on_execute(self) -> Success:
        return Success(message="done")


class _FailingConstructionCapability(BaseAgentCapability):
    name = "failing_cmd"
    channels = {ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT)}

    def __init__(self, agent: Agent, task: Task):
        super().__init__(agent=agent, task=task)
        raise RuntimeError("construction failed after the channels were bound")


async def _wait_until(predicate) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.01)


async def _submit_shell(harness: AgentHarness, agent: Agent) -> Task:
    _ShellCapability.release = asyncio.Event()
    harness.offer(_ShellCapability)
    task = await agent.submit_task(command=_ShellCapability.name, arguments={})
    await asyncio.sleep(0)
    return task


def _channel(harness: AgentHarness, task: Task, name: str):
    return harness.channels_service.get_channel(
        channel_id=task.channels[name]["channel_id"]
    )


async def _finish(task: Task) -> None:
    _ShellCapability.release.set()
    await _wait_until(lambda: task.status.state in _TERMINAL)
    await asyncio.sleep(0.01)


async def test_a_task_opens_and_records_one_channel_per_declared_spec(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)

    assert set(task.channels) == {"stdout", "stdin", "tty"}
    assert task.channels["stdin"]["direction"] == "INPUT"
    assert task.channels["stdin"]["content_type"] == "application/octet-stream"
    opened = {
        str(channel.channel_id) for channel in harness.channels_service.list_channels()
    }
    assert opened == {channel["channel_id"] for channel in task.channels.values()}
    assert task.to_json()["channels"] == task.channels
    for name, recorded in task.channels.items():
        assert _channel(harness=harness, task=task, name=name).spec.name == name
        assert recorded["direction"] == str(
            _channel(harness=harness, task=task, name=name).spec.direction
        )


async def test_the_capability_writes_to_the_channels_it_was_bound(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    peer = harness.channels_service.attach(
        channel_id=task.channels["stdout"]["channel_id"]
    )

    assert await asyncio.wait_for(peer.receive(), timeout=1) == b"hello"
    await _finish(task=task)


async def test_each_task_gets_its_own_channels(harness: AgentHarness, agent: Agent):
    first = await _submit_shell(harness=harness, agent=agent)
    second = await _submit_shell(harness=harness, agent=agent)

    assert (
        first.channels["stdout"]["channel_id"]
        != second.channels["stdout"]["channel_id"]
    )
    assert len(harness.channels_service.list_channels()) == 6


async def test_a_capability_declaring_no_channels_opens_none(
    harness: AgentHarness, agent: Agent
):
    harness.offer(_PlainCapability)

    task = await agent.submit_task(command=_PlainCapability.name, arguments={})

    assert task.channels == {}
    assert harness.channels_service.list_channels() == []


async def test_a_capability_that_fails_to_construct_leaves_no_channel_behind(
    harness: AgentHarness, agent: Agent
):
    harness.offer(_FailingConstructionCapability)

    with pytest.raises(RuntimeError):
        await agent.submit_task(
            command=_FailingConstructionCapability.name, arguments={}
        )

    assert harness.channels_service.list_channels() == []
    assert harness.tasks_service.get_all_tasks() == []


async def test_finishing_keeps_output_readable_and_ends_input(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    stdout = _channel(harness=harness, task=task, name="stdout")
    tty = _channel(harness=harness, task=task, name="tty")

    await _finish(task=task)

    with pytest.raises(ChannelNotFoundError):
        _channel(harness=harness, task=task, name="stdin")
    assert stdout.outbound_state is ChannelOutboundState.CLOSED
    assert tty.outbound_state is ChannelOutboundState.DRAINED
    assert tty.inbound_state is ChannelInboundState.RECEIVER_GONE
    peer = harness.channels_service.attach(channel_id=stdout.channel_id)
    assert await peer.receive() == b"hello"
    assert await peer.receive() == b"goodbye"
    assert await peer.receive() is END_OF_STREAM


class _HeldCompletionEvents(RecordingEventsService):
    # Holds the task completion event open, like a slow completion handler would.
    def __init__(self) -> None:
        super().__init__()
        self.completing = asyncio.Event()
        self.release = asyncio.Event()

    async def trigger_event(self, event_type, message, data) -> None:
        await super().trigger_event(event_type=event_type, message=message, data=data)
        if event_type == EventType.AGENT_TASK_COMPLETED:
            self.completing.set()
            await self.release.wait()


async def test_input_ends_before_completion_handlers_run():
    events = _HeldCompletionEvents()
    harness = AgentHarness(events=events)
    agent = harness.register_agent()
    task = await _submit_shell(harness=harness, agent=agent)
    stdin = _channel(harness=harness, task=task, name="stdin")
    tty = _channel(harness=harness, task=task, name="tty")

    _ShellCapability.release.set()
    await asyncio.wait_for(events.completing.wait(), timeout=2)
    await asyncio.sleep(0)

    assert stdin.is_disposed
    assert tty.inbound_state is ChannelInboundState.RECEIVER_GONE
    events.release.set()


async def test_deleting_a_task_disposes_its_channels(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    await _finish(task=task)

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert harness.channels_service.list_channels() == []


async def test_deleting_a_queued_task_disposes_channels_its_capability_still_uses(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    stdout = _channel(harness=harness, task=task, name="stdout")

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert stdout.is_disposed
    assert harness.channels_service.list_channels() == []


async def test_removing_an_agent_disposes_the_channels_of_all_its_tasks(
    harness: AgentHarness, agent: Agent
):
    finished = await _submit_shell(harness=harness, agent=agent)
    await _finish(task=finished)
    running = await _submit_shell(harness=harness, agent=agent)

    agent.error_pending_tasks(error_message="agent removed")

    assert harness.channels_service.list_channels() == []
    assert running.channels and finished.channels
