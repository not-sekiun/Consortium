import asyncio
import contextlib
import pathlib
import uuid
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.api.models.enums import EventType, TaskState
from consortium.framework._core.extensions import ExtensionServicesMixin
from consortium.framework.agents import BaseAgentHandler
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import (
    TaskInputMessageModel,
    TaskLaunchMessageModel,
)
from consortium.framework.listeners import BaseListener
from consortium.framework.objects.task_objects import Task
from consortium.server.database.database_models import Base
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.objects.agent_objects import Agent
from consortium.server.objects.agent_outboxes import AgentOutboxes
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.connected_agents_service import ConnectedAgentsService
from consortium.server.services.task_execution_service import TaskExecutionService
from consortium.server.services.tasks_service import TasksService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import RecordingEventsService


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class ParkedCapability(ExtensionServicesMixin):
    """Duck-typed stand-in for a BaseAgentCapability that parks until it is cancelled.

    It carries only what submitting and executing a task use: a name, options, channels,
    a validating function, an inbox, an outbox and execute(), plus the `services` a real
    capability is bound with. A real BaseAgentCapability needs the assets and artifacts
    services to construct, none of which task routing touches. Its two queues are bound
    onto it by the server, exactly as they are for a real capability.

    Each instance appends itself to its class's `instances`, which the harness gives
    every submitted capability class fresh, so a test gets back the instance behind
    its task.
    """

    name = "parked"
    options: dict = {}
    channels: dict = {}
    validating_function = None
    instances: list[ParkedCapability]

    def __init__(self, agent: Agent, task: Task):
        self.task = task
        self.inbox: TaskMessagesQueue = self._task_messages_inbox
        self.outbox: TaskMessagesQueue = self._task_messages_outbox
        self.started = asyncio.Event()
        self.cancelled = False
        type(self).instances.append(self)

    # An agent lists its capabilities when it is serialized for an event.
    @classmethod
    def to_json(cls) -> dict:
        return {"name": cls.name}

    async def execute(self, task_launch_message: TaskLaunchMessageModel):
        self.started.set()
        try:
            return await self.on_execute()
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def on_execute(self):
        await asyncio.Event().wait()


class _Handler(BaseAgentHandler):
    label = "tests.stub_handler"
    agent_type = "stub-agent-type"


class AgentHarness:
    """Real task, execution, database and agent services around one stub agent handler."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.events = RecordingEventsService()
        self.tasks_database = TasksDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        self.channels_service = ChannelsService(events_service=self.events)
        self.tasks_service = TasksService(
            events_service=self.events,
            tasks_database=self.tasks_database,
            channels_service=self.channels_service,
        )
        self.task_execution_service = TaskExecutionService(
            events_service=self.events,
            tasks_service=self.tasks_service,
            channels_service=self.channels_service,
        )
        self.agent_handler = _Handler()
        self.agent_handler.capabilities = {}
        # What the server binds onto a handler it loads. Artifact calls are awaited by
        # the file manager a capability's services carry.
        self.agent_handler._services = make_extension_services(
            artifacts=AsyncMock(), channels=self.channels_service
        )
        agent_handlers_service = MagicMock()
        agent_handlers_service.get_by_agent_type.return_value = self.agent_handler
        self._attached_listeners: dict[uuid.UUID, BaseListener] = {}
        self.listeners_service = MagicMock()
        self.listeners_service.get.side_effect = self._get_listener
        self.agents_service = AgentsService(
            events_service=self.events,
            task_execution_service=self.task_execution_service,
            listeners_service=self.listeners_service,
            payloads_service=MagicMock(),
            agent_handlers_service=agent_handlers_service,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        )

    def _get_listener(self, listener_id: str | uuid.UUID) -> Any:
        try:
            key = uuid.UUID(str(listener_id))
        except ValueError:
            key = None
        if key is not None and key in self._attached_listeners:
            return self._attached_listeners[key]
        return MagicMock(listener_id=listener_id)

    def attach_listener(self, listener: BaseListener) -> ConnectedAgentsService:
        """Bind a real listener to this harness using the real ConnectedAgentsService."""
        if not hasattr(listener, "creating_listener_template"):
            listener.creating_listener_template = MagicMock(
                listener_type=type(listener).__name__
            )
        self._attached_listeners[listener.listener_id] = listener
        listener._services = make_extension_services(
            agents=self.agents_service,
            listeners=self.listeners_service,
            tasks=self.tasks_service,
            channels=self.channels_service,
            events=self.events,
        )._for_listener(listener=listener)
        return listener._services.connected_agents

    @contextlib.asynccontextmanager
    async def running_listener(self, listener: BaseListener):
        """Attach, start, and cleanly stop a real listener around a test block."""
        self.attach_listener(listener)
        await listener.start()
        try:
            yield listener
        finally:
            try:
                await listener.stop()
            finally:
                self._attached_listeners.pop(listener.listener_id, None)

    async def wait_for_agent(
        self, count: int = 1, timeout: float = 10.0, replacing: Agent | None = None
    ) -> Agent:
        """Wait until at least ``count`` agents are registered, not counting the one that
        reconnects as a new one if ``replacing`` is given, and return the latest."""
        async with asyncio.timeout(timeout):
            while True:
                agents = [
                    agent
                    for agent in self.agents_service.get_all()
                    if agent is not replacing
                ]
                if len(agents) >= count:
                    return agents[-1]
                await asyncio.sleep(0.01)

    async def register_agent(self) -> Agent:
        return await self.agents_service.register(
            listener_id=uuid.uuid4(), agent_type=self.agent_handler.agent_type
        )

    def offer(self, capability: type) -> None:
        self.agent_handler.capabilities[capability.name] = capability
        # An agent supports what its handler had when it registered, which was before this.
        for agent in self.agents_service.get_all():
            agent.supported_capabilities |= {capability.name}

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
        task = await self.task(agent, submitted)
        # A task is returned once it is recorded. Wait for its capability to start so a
        # test acts on one that is genuinely in flight. One that cannot be created never
        # starts.
        async with asyncio.timeout(5):
            while not submitted.instances:
                await asyncio.sleep(0)
            started = submitted.instances.pop()
            await started.started.wait()
        return task, started

    async def task(self, agent: Agent, capability: type) -> Task:
        self.offer(capability)
        return await self.agents_service.task(
            agent_id=agent.agent_id, command=capability.name, arguments={}
        )

    def outboxes(self, agent: Agent) -> AgentOutboxes:
        return self.task_execution_service.get_outboxes(agent_id=agent.agent_id)

    async def launch(self, agent: Agent, task: Task, capability: ParkedCapability):
        """Move a QUEUED task to RUNNING the way the server does: by delivering its
        launch message to the agent through the muxer."""
        await capability.outbox.put(
            TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
        )
        await self.outboxes(agent).get_next_task_message(
            task_id=task.task_id, timeout=0
        )
        refreshed = await self.tasks_service.get(task_id=task.task_id)
        assert refreshed.state == TaskState.RUNNING

    async def wait_for_terminal(self, task_id: uuid.UUID) -> Task:
        # Long, because a slow machine can take half a second for each database write.
        async with asyncio.timeout(30):
            while True:
                task = await self.tasks_service.find(task_id=task_id)
                if task is not None and task.state not in (
                    TaskState.QUEUED,
                    TaskState.RUNNING,
                ):
                    return task
                await asyncio.sleep(0.01)

    def completions(self) -> int:
        return len(self.events.events_of_type(EventType.TASK_COMPLETED))

    async def wait_for_completions(self, count: int = 1) -> None:
        for _ in range(200):
            if self.completions() >= count:
                break
            await asyncio.sleep(0.01)
        assert self.completions() == count


def input_message(task: Task, **data) -> TaskInputMessageModel:
    return TaskInputMessageModel(task_id=task.task_id, data=data)


@contextlib.asynccontextmanager
async def running_harness(tmp_path: pathlib.Path):
    engine = create_engine(
        f"sqlite+aiosqlite:///{(tmp_path / 'agent_harness.sqlite').as_posix()}"
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    harness = AgentHarness(engine=engine)
    try:
        yield harness
    finally:
        # End every task still unfinished so no execution outlives its test.
        for agent in harness.agents_service.get_all():
            await harness.agents_service.delete(agent_id=agent.agent_id)
        for task in await harness.tasks_service.get_all():
            await harness.wait_for_terminal(task.task_id)
        await engine.dispose()


@pytest.fixture
async def harness(tmp_path: pathlib.Path):
    async with running_harness(tmp_path=tmp_path) as harness:
        yield harness


# Async because registration awaits ON_REGISTERED hooks and schedules AGENT_REGISTERED.
@pytest.fixture
async def agent(harness: AgentHarness) -> Agent:
    return await harness.register_agent()
