import asyncio
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import EventType
from consortium.framework._core.extensions import ExtensionServicesMixin
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import (
    TaskInputMessageModel,
    TaskLaunchMessageModel,
)
from consortium.server.objects.agent_objects import Agent
from consortium.server.objects.task_objects import Task, TaskState
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.task_runtime_service import TaskRuntimeService
from consortium.server.services.tasks_service import TasksService
from tests.services_tests.conftest import RecordingEventsService


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class ParkedCapability(ExtensionServicesMixin):
    """Duck-typed stand-in for a BaseAgentCapability that parks until it is cancelled.

    It carries only what Agent.submit_task and the task handler use: a name, options, a
    validating function, an inbox, an outbox, channels and execute(), plus the `services` a real
    capability is bound with. A real BaseAgentCapability needs the assets and artifacts
    services to construct, none of which task routing touches. The outbox is wired to `agent._outbox_activity` exactly as the framework's
    `_AgentCommunicator` does, since that shared condition is how
    get_next_task_message_any() is woken.

    Each instance appends itself to its class's `instances`, which the harness gives every
    submitted capability class fresh, so a test gets back the instance behind its task.
    """

    name = "parked"
    options: dict = {}
    channels: dict = {}
    validating_function = None
    outbox_class: type[TaskMessagesQueue] = TaskMessagesQueue
    instances: list[ParkedCapability]

    def __init__(self, agent: Agent, task: Task):
        self.task = task
        self.inbox = self._task_messages_inbox = TaskMessagesQueue()
        self.outbox = self._task_messages_outbox = self.outbox_class(
            queue_activity_notifier=agent._outbox_activity
        )
        self.channels = self._channels
        self.started = asyncio.Event()
        self.cancelled = False
        type(self).instances.append(self)

    # Mirrors BaseAgentCapability.execute(): run the body, then shut both queues down
    # gracefully so readers see end of stream once buffered output is drained.
    async def execute(self, task_launch_message: TaskLaunchMessageModel):
        self.started.set()
        try:
            return await self.on_execute()
        except asyncio.CancelledError:
            self.cancelled = True
            raise
        finally:
            for queue in (self.inbox, self.outbox):
                await queue.shutdown(immediate=False)

    async def on_execute(self):
        await asyncio.Event().wait()


class _AgentType:
    def __init__(self) -> None:
        self.agent_capabilities: dict[str, type] = {}
        # What `AgentProfileKind` binds onto a loaded agent type.
        self.services = MagicMock()

    def __str__(self) -> str:
        return "stub-agent-type"

    def to_json(self) -> dict:
        return {"name": str(self)}


class AgentHarness:
    """Real task, runtime and agent services around agents of one stub agent type."""

    def __init__(self, events: RecordingEventsService) -> None:
        self.events = events
        self.task_runtime_service = TaskRuntimeService()
        self.channels_service = ChannelsService()
        self.tasks_service = TasksService(
            events_service=self.events,
            task_runtime_service=self.task_runtime_service,
            channels_service=self.channels_service,
        )
        self.agent_type = _AgentType()
        c2_types_service = MagicMock()
        c2_types_service.get_agent_type_by_name.return_value = self.agent_type
        self.agents_service = AgentsService(
            events_service=self.events,
            tasks_service=self.tasks_service,
            task_runtime_service=self.task_runtime_service,
            channels_service=self.channels_service,
            listeners_service=MagicMock(),
            payloads_service=MagicMock(),
            c2_types_service=c2_types_service,
        )

    def register_agent(self) -> Agent:
        return self.agents_service.register_agent(
            listener_id=uuid.uuid4(), agent_type="stub-agent-type"
        )

    def offer(self, capability: type) -> None:
        self.agent_type.agent_capabilities[capability.name] = capability

    async def submit(
        self,
        agent: Agent,
        capability: type[ParkedCapability] = ParkedCapability,
        **class_attributes,
    ) -> tuple[Task, ParkedCapability]:
        submitted = type(
            capability.__name__,
            (capability,),
            {"instances": [], **class_attributes},
        )
        self.offer(submitted)
        task = await agent.submit_task(command=submitted.name, arguments={})
        # Let the capability reach its first suspension point so a test acts on a
        # genuinely in-flight capability rather than one that has not started.
        await asyncio.sleep(0)
        return task, submitted.instances.pop()

    async def launch(self, agent: Agent, task: Task, capability: ParkedCapability):
        """Move a QUEUED task to RUNNING the way the server does: by delivering its launch
        message to the agent through the muxer."""
        await capability.outbox.put(
            TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
        )
        await agent.get_next_task_message_by_task_id(task_id=task.task_id, timeout=0)
        assert task.status.state == TaskState.RUNNING

    def completions(self) -> int:
        return len(self.events.events_of_type(EventType.AGENT_TASK_COMPLETED))


def input_message(task: Task, **data) -> TaskInputMessageModel:
    return TaskInputMessageModel(task_id=task.task_id, data=data)


@pytest.fixture
async def harness():
    harness = AgentHarness(events=RecordingEventsService())
    yield harness
    # Cancel every capability still parked so no handler outlives its test.
    for agent in harness.agents_service.get_all_agents():
        agent.error_pending_tasks(error_message="test teardown")
    await asyncio.sleep(0)


# Async because registration schedules its AGENT_REGISTERED event on the running loop.
@pytest.fixture
async def agent(harness: AgentHarness) -> Agent:
    return harness.register_agent()
