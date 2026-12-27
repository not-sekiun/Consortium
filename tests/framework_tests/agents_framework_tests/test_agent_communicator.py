import uuid
from types import SimpleNamespace

import pytest

from consortium.framework._core.extensions import construct_bound
from consortium.framework.agents._agent_communicator import _AgentCommunicator
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import TaskOutputMessageModel
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCommunicationEndOfStreamError,
)


def _make_communicator() -> tuple[_AgentCommunicator, SimpleNamespace, SimpleNamespace]:
    # The inbox is fed through `_task_messages_inbox` below: in the server it is filled
    # when an agent posts a result, which needs a whole agent and task around a
    # capability, and this file tests only the communicator's receive contract.
    # _AgentCommunicator only uses the agent and the task to describe itself in the end of
    # stream error, so a lightweight stand-in for each is enough.
    agent = SimpleNamespace(agent_id=uuid.uuid4(), name="test-agent")
    task = SimpleNamespace(task_id=uuid.uuid4(), command="mock_cmd")
    communicator = construct_bound(
        cls=_AgentCommunicator,
        bind=lambda communicator: {
            "_task_messages_inbox": TaskMessagesQueue(),
            "_task_messages_outbox": TaskMessagesQueue(),
        },
        arguments={"agent": agent, "task": task},
    )
    return communicator, agent, task


def _output_message(task_id: uuid.UUID) -> TaskOutputMessageModel:
    return TaskOutputMessageModel(task_id=task_id, success=True, message="ok")


@pytest.mark.anyio
async def test_recv_returns_message_from_inbox():
    communicator, _, task = _make_communicator()
    message = _output_message(task.task_id)
    await communicator._task_messages_inbox.put(message)

    assert await communicator.recv_from_agent() == message


@pytest.mark.anyio
async def test_recv_propagates_timeout_error():
    # A timeout is a transient miss and must surface as TimeoutError, never as the end of
    # stream error.
    communicator, _, _ = _make_communicator()

    with pytest.raises(TimeoutError):
        await communicator.recv_from_agent(timeout=0)


# A communicator is coordinated with the remote endpoint, so reaching end of stream is a
# genuine error rather than a normal termination signal. Buffered messages are still
# served first, and the error names the task it was waiting on.
@pytest.mark.anyio
async def test_recv_drains_buffered_messages_then_raises_on_end_of_stream():
    communicator, _, task = _make_communicator()
    message = _output_message(task.task_id)
    await communicator._task_messages_inbox.put(message)
    await communicator._task_messages_inbox.shutdown()

    assert await communicator.recv_from_agent() == message
    with pytest.raises(AgentCommunicationEndOfStreamError) as exc_info:
        await communicator.recv_from_agent()

    assert task.command in str(exc_info.value)
    assert str(task.task_id) in str(exc_info.value)


@pytest.mark.anyio
async def test_send_and_recv_raises_on_end_of_stream():
    # The send half succeeds (it writes to the outbox) but the coordinated receive half
    # hits end of stream, which must raise.
    communicator, _, _ = _make_communicator()
    await communicator._task_messages_inbox.shutdown()

    with pytest.raises(AgentCommunicationEndOfStreamError):
        await communicator.send_and_recv_from_agent(data={"k": "v"})
