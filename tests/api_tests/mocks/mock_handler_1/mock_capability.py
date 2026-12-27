import asyncio

from consortium.framework.agents.agent_message_models import TaskLaunchMessageModel
from consortium.framework.agents.agent_outcomes import Success
from consortium.framework.agents.base_agent_capability import BaseAgentCapability
from consortium.framework.agents.opsec import OpSec
from consortium.framework.channels import ChannelDirection, ChannelSpec


class MockCapability(BaseAgentCapability):
    name = "mock_cmd"
    description = "No-op capability that returns success immediately for API tests."
    authors = {"test"}
    opsec_level = OpSec.SILENT(
        reason="No-op test capability with no host or network activity."
    )

    async def execute(self, task_launch_message: TaskLaunchMessageModel) -> Success:
        return Success(message="mock success", data={"result": "ok"})


class MockBlockingCapability(BaseAgentCapability):
    # Runs until it is stopped. Its task stays QUEUED: only an agent that collects the
    # launch message makes it RUNNING, and no listener does that in these tests.
    name = "mock_blocking_cmd"
    description = "No-op capability that blocks so the task stays QUEUED for API tests."
    authors = {"test"}

    async def execute(self, task_launch_message: TaskLaunchMessageModel) -> Success:
        await asyncio.Event().wait()
        return Success(message="mock success")


class MockStreamingCapability(BaseAgentCapability):
    # Declares an OUTPUT channel and writes one message to it, so API tests can follow a
    # task's channel map to an open channel.
    name = "mock_streaming_cmd"
    description = "Writes one message to its stdout channel for API tests."
    authors = {"test"}
    channels = {
        ChannelSpec(
            name="stdout", direction=ChannelDirection.OUTPUT, content_type="text/plain"
        )
    }

    async def on_execute(self) -> Success:
        await self.channels["stdout"].put(b"streamed")
        return Success(message="mock streamed")
