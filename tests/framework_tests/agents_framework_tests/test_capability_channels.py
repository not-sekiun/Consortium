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
    OpenChannel,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TasksDatabaseError,
)
from consortium.server.objects.agent_objects import Agent
from consortium.server.objects.task_objects import Task
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness

pytestmark = pytest.mark.anyio

# The server opens a capability's declared channels for every task it runs, binds them
# into the capability, records their IDs on the task and disposes them as the task goes.
# These run real capabilities against a real channels service.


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
    started: asyncio.Event
    release: asyncio.Event

    async def on_execute(self) -> Success:
        await self.channels["stdout"].put(b"hello")
        type(self).started.set()
        await type(self).release.wait()
        await self.channels["stdout"].put(b"goodbye")
        return Success(message="done")


class _PlainCapability(BaseAgentCapability):
    name = "plain_cmd"

    async def on_execute(self) -> Success:
        return Success(message="done")


class _FailingConstructionCapability(BaseAgentCapability):
    name = "failing_cmd"
    channels = {
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT),
        ChannelSpec(name="stdin", direction=ChannelDirection.INPUT),
    }

    def __init__(self, agent: Agent, task: Task):
        super().__init__(agent=agent, task=task)
        raise RuntimeError("construction failed after the channels were bound")


class _DisposingCapability(BaseAgentCapability):
    name = "disposing_cmd"
    channels = {
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT),
        ChannelSpec(name="stdin", direction=ChannelDirection.INPUT),
    }

    async def on_execute(self) -> Success:
        for channel in self.channels.values():
            self.services.channels_service.dispose(channel_id=channel.channel_id)
        return Success(message="done")


class _BlockedCapability(BaseAgentCapability):
    name = "blocked_cmd"
    channels = {
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT, capacity=1)
    }

    # Nobody reads the channel, so the second message waits for space forever.
    async def on_execute(self) -> None:
        await self.channels["stdout"].put(b"1")
        await self.channels["stdout"].put(b"2")


async def _submit_shell(harness: AgentHarness, agent: Agent) -> Task:
    _ShellCapability.started = asyncio.Event()
    _ShellCapability.release = asyncio.Event()
    task = await harness.task(agent, _ShellCapability)
    await asyncio.wait_for(_ShellCapability.started.wait(), timeout=2)
    return task


async def _finish(harness: AgentHarness, task: Task) -> Task:
    _ShellCapability.release.set()
    return await harness.wait_for_terminal(task.task_id)


def _channel(harness: AgentHarness, task: Task, name: str) -> OpenChannel:
    return harness.channels_service.get_channel(
        channel_id=task.channels[name]["channel_id"]
    )


async def _wait_until_no_channel_is_open(harness: AgentHarness) -> None:
    async with asyncio.timeout(2):
        while harness.channels_service.list_channels():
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
    for name in task.channels:
        assert _channel(harness=harness, task=task, name=name).spec.name == name
    # Everything that describes the task says so: its record and its events.
    stored = await harness.tasks_service.get_task_by_task_id(task_id=task.task_id)
    assert stored.channels == task.channels
    (tasked,) = harness.events.events_of_type(EventType.AGENT_TASKED)
    assert tasked.data["task"]["channels"] == task.channels


async def test_the_capability_writes_to_the_channels_it_was_bound(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    peer = harness.channels_service.attach(
        channel_id=task.channels["stdout"]["channel_id"]
    )

    assert await asyncio.wait_for(peer.receive(), timeout=1) == b"hello"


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
    task = await harness.task(agent, _PlainCapability)

    assert task.channels == {}
    assert harness.channels_service.list_channels() == []


async def test_a_task_that_cannot_be_recorded_leaves_no_channel_behind(
    harness: AgentHarness, agent: Agent, monkeypatch
):
    async def fail(**_kwargs):
        raise BaseDatabaseError(message="the database is down")

    monkeypatch.setattr(harness.tasks_database, "create_task", fail)

    with pytest.raises(TasksDatabaseError):
        await harness.task(agent, _ShellCapability)

    assert harness.channels_service.list_channels() == []


async def test_a_capability_that_fails_to_construct_ends_its_channels(
    harness: AgentHarness, agent: Agent
):
    task = await harness.task(agent, _FailingConstructionCapability)

    finished = await harness.wait_for_terminal(task.task_id)

    assert finished.state == TaskState.ERRORED
    assert set(task.channels) == {"stdout", "stdin"}
    assert harness.channels_service.list_channels() == []


async def test_a_capability_may_dispose_its_own_channels(
    harness: AgentHarness, agent: Agent
):
    task = await harness.task(agent, _DisposingCapability)

    finished = await harness.wait_for_terminal(task.task_id)
    assert finished.state == TaskState.SUCCEEDED
    assert harness.channels_service.list_channels() == []


async def test_finishing_keeps_output_until_it_is_read_and_ends_input(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    stdout = _channel(harness=harness, task=task, name="stdout")
    stdin = _channel(harness=harness, task=task, name="stdin")
    tty = _channel(harness=harness, task=task, name="tty")

    await _finish(harness=harness, task=task)

    # By the time the task is recorded as ended, no client is left sending to it, and
    # only what still holds output is left.
    assert stdin.is_disposed
    assert tty.is_disposed
    assert stdout.outbound_state is ChannelOutboundState.CLOSED
    peer = harness.channels_service.attach(channel_id=stdout.channel_id)
    assert await peer.receive() == b"hello"
    assert await peer.receive() == b"goodbye"
    assert await peer.receive() is END_OF_STREAM
    harness.channels_service.detach(peer=peer)
    assert harness.channels_service.list_channels() == []


async def test_a_client_attached_when_the_capability_finishes_reads_to_the_end(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    tty = _channel(harness=harness, task=task, name="tty")
    peer = harness.channels_service.attach(channel_id=tty.channel_id)

    await _finish(harness=harness, task=task)

    assert not tty.is_disposed
    assert tty.inbound_state is ChannelInboundState.RECEIVER_GONE
    assert await peer.receive() is END_OF_STREAM
    harness.channels_service.detach(peer=peer)
    assert tty.is_disposed


async def test_cancelling_a_task_blocked_on_a_full_channel_keeps_what_was_sent(
    harness: AgentHarness, agent: Agent
):
    task = await harness.task(agent, _BlockedCapability)
    stdout = _channel(harness=harness, task=task, name="stdout")
    async with asyncio.timeout(2):
        while not stdout.outbound_buffered_bytes:
            await asyncio.sleep(0.01)

    await harness.task_execution_service.cancel_task(task_id=task.task_id)

    finished = await harness.wait_for_terminal(task.task_id)
    assert finished.state == TaskState.CANCELLED
    peer = harness.channels_service.attach(channel_id=stdout.channel_id)
    assert await peer.receive() == b"1"
    assert await peer.receive() is END_OF_STREAM


async def test_deleting_a_task_disposes_its_channels(
    harness: AgentHarness, agent: Agent
):
    task = await _submit_shell(harness=harness, agent=agent)
    await _finish(harness=harness, task=task)

    await harness.tasks_service.delete_task_by_task_id(task_id=task.task_id)

    assert harness.channels_service.list_channels() == []


async def test_removing_an_agent_disposes_the_channels_of_all_its_tasks(
    harness: AgentHarness, agent: Agent
):
    other_agent = harness.register_agent()
    others = await _submit_shell(harness=harness, agent=other_agent)
    await _finish(harness=harness, task=others)
    finished = await _submit_shell(harness=harness, agent=agent)
    await _finish(harness=harness, task=finished)
    running = await _submit_shell(harness=harness, agent=agent)

    await harness.agents_service.delete_agent_by_agent_id(agent_id=agent.agent_id)

    # The removal ends the running task and is its reported outcome: losing its channels
    # must not make the capability fail first.
    ended = await harness.wait_for_terminal(running.task_id)
    assert ended.state == TaskState.ERRORED
    assert "agent was deleted" in ended.error.message
    async with asyncio.timeout(2):
        while {
            str(channel.channel_id)
            for channel in harness.channels_service.list_channels()
        } != {others.channels["stdout"]["channel_id"]}:
            await asyncio.sleep(0.01)
    await harness.agents_service.delete_agent_by_agent_id(agent_id=other_agent.agent_id)
    await _wait_until_no_channel_is_open(harness=harness)
