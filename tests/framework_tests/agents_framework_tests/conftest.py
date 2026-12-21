import asyncio
import contextlib
import pathlib
import uuid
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
from consortium.server.database.database_models import Base
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.objects.agent_objects import Agent
from consortium.server.objects.task_objects import Task
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.task_runtime_service import TaskRuntimeService
from consortium.server.services.tasks_service import TasksService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import RecordingEventsService


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


class ParkedCapability(ExtensionServicesMixin):
    """Duck-typed stand-in for a BaseAgentCapability that parks until it is cancelled.

    It carries only what Agent.submit_task and the task handler use: a name, options, a
    validating function, an inbox, an outbox and execute(), plus the `services` a real
    capability is bound with. A real BaseAgentCapability needs the assets and artifacts
    services to construct, none of which task routing touches. The outbox is wired to
    `agent._outbox_activity` exactly as the framework's `_AgentCommunicator` does,
    since that shared condition is how get_next_task_message_any() is woken.

    Each instance appends itself to its class's `instances`, which the harness gives
    every submitted capability class fresh, so a test gets back the instance behind
    its task.
    """

    name = "parked"
    options: dict = {}
    validating_function = None
    outbox_class: type[TaskMessagesQueue] = TaskMessagesQueue
    instances: list[ParkedCapability]

    def __init__(self, agent: Agent, task: Task):
        self.task = task
        self.inbox = self._task_messages_inbox = TaskMessagesQueue()
        self.outbox = self._task_messages_outbox = self.outbox_class(
            queue_activity_notifier=agent._outbox_activity
        )
        self.started = asyncio.Event()
        self.cancelled = False
        type(self).instances.append(self)

    # An agent lists its capabilities when it is serialized for an event.
    @classmethod
    def to_json(cls) -> dict:
        return {"name": cls.name}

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


class _Handler(BaseAgentHandler):
    label = "tests.stub_handler"
    agent_type = "stub-agent-type"


class AgentHarness:
    """Real task, runtime, database and agent services around one stub agent handler."""

    def __init__(self, engine: AsyncEngine) -> None:
        self.engine = engine
        self.events = RecordingEventsService()
        self.task_runtime_service = TaskRuntimeService()
        self.tasks_database = TasksDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        self.tasks_service = TasksService(
            events_service=self.events,
            task_runtime_service=self.task_runtime_service,
            tasks_database=self.tasks_database,
        )
        self.agent_handler = _Handler()
        self.agent_handler.capabilities = {}
        # What the server binds onto a handler it loads. Artifact calls are awaited by
        # the file manager a capability's services carry.
        self.agent_handler._services = make_extension_services(
            artifacts_service=AsyncMock()
        )
        agent_handlers_service = MagicMock()
        agent_handlers_service.get_agent_handler_by_agent_type.return_value = (
            self.agent_handler
        )
        self.agents_service = AgentsService(
            events_service=self.events,
            tasks_service=self.tasks_service,
            task_runtime_service=self.task_runtime_service,
            listeners_service=MagicMock(),
            payloads_service=MagicMock(),
            agent_handlers_service=agent_handlers_service,
        )

    def register_agent(self) -> Agent:
        return self.agents_service.register_agent(
            listener_id=uuid.uuid4(), agent_type=self.agent_handler.agent_type
        )

    def offer(self, capability: type) -> None:
        self.agent_handler.capabilities[capability.name] = capability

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
        """Move a QUEUED task to RUNNING the way the server does: by delivering its
        launch message to the agent through the muxer."""
        await capability.outbox.put(
            TaskLaunchMessageModel(task_id=task.task_id, command=task.command)
        )
        await agent.get_next_task_message_by_task_id(task_id=task.task_id, timeout=0)
        refreshed = await agent.get_task_by_task_id(task_id=task.task_id)
        assert refreshed.state == TaskState.RUNNING

    async def wait_for_terminal(self, task_id: uuid.UUID) -> Task:
        for _ in range(100):
            task = await self.tasks_service.find_task(task_id=task_id)
            if task is not None and task.state not in (
                TaskState.QUEUED,
                TaskState.RUNNING,
            ):
                return task
            await asyncio.sleep(0.01)
        raise AssertionError(f"Task {task_id} did not reach a terminal state in time.")

    def completions(self) -> int:
        return len(self.events.events_of_type(EventType.AGENT_TASK_COMPLETED))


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
        # Cancel every capability still parked so no handler outlives its test.
        for agent in harness.agents_service.get_all_agents():
            await agent.error_pending_tasks(error_message="test teardown")
        await asyncio.sleep(0)
        await engine.dispose()


@pytest.fixture
async def harness(tmp_path: pathlib.Path):
    async with running_harness(tmp_path=tmp_path) as harness:
        yield harness


# Async because registration schedules its AGENT_REGISTERED event on the running loop.
@pytest.fixture
async def agent(harness: AgentHarness) -> Agent:
    return harness.register_agent()
