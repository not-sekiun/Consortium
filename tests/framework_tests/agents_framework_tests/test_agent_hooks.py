import asyncio
import pathlib
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import (
    EventType,
    StageSourceType,
    StageStatus,
    TaskState,
)
from consortium.framework.agents import (
    AgentLifecycleEvent,
    AgentRegistrationDeniedError as SignalAgentRegistrationDeniedError,
    BaseAgentCapability,
    BaseAgentHandler,
    BaseAgentHook,
    RegistrationMessageModel,
    TaskLaunchMessageModel,
)
from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.framework_exceptions import (
    DuplicateAgentHookNameError,
    EmptyAgentHookExecutionTriggersError,
    EmptyAgentHookNameError,
    InvalidAgentHookConfigurationParameterTypeError,
    InvalidExtensionConfigurationParameterTypeError,
    MissingAgentHookConfigurationParameterError,
)
from consortium.framework.listeners import BaseListener, BaseListenerTemplate
from consortium.framework.object_exceptions import (
    AgentRegistrationDeniedError,
)
from consortium.framework.options import SingleValueOption
from consortium.server.database.engine import create_session_factory
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.database.tasks_database import TasksDatabase
from consortium.server.models.repository_models import RepositoryName
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.agents_service import AgentsService
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.repository_service import RepositoryService
from consortium.server.services.staging_service import StagingService
from consortium.server.services.task_execution_service import TaskExecutionService
from consortium.server.services.tasks_service import TasksService
from consortium.server.services.user_accounts_service import UserAccountsService
from consortium.server.utils.background_task_utils import wait_for_background_tasks
from tests.database_helpers import create_in_memory_test_engine
from tests.extension_services_helpers import make_extension_services
from tests.framework_tests.agents_framework_tests.conftest import AgentHarness
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


# ---------------------------------------------------------------------------
# Class-level configuration validation
# ---------------------------------------------------------------------------


def test_agent_hook_rejects_missing_or_invalid_configuration():
    with pytest.raises(MissingAgentHookConfigurationParameterError):

        class _NoName(BaseAgentHook):
            execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    with pytest.raises(MissingAgentHookConfigurationParameterError):

        class _NoTriggers(BaseAgentHook):
            name = "missing-triggers"

    with pytest.raises(EmptyAgentHookNameError):

        class _EmptyName(BaseAgentHook):
            name = ""
            execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    with pytest.raises(EmptyAgentHookExecutionTriggersError):

        class _EmptyTriggers(BaseAgentHook):
            name = "empty-triggers"
            execution_triggers = set()

    with pytest.raises(InvalidAgentHookConfigurationParameterTypeError):

        class _BadNameType(BaseAgentHook):
            name = 123  # type: ignore[assignment]
            execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    with pytest.raises(InvalidAgentHookConfigurationParameterTypeError):

        class _BadTriggerValue(BaseAgentHook):
            name = "bad-trigger"
            execution_triggers = {"NOT_AN_EVENT"}  # type: ignore[assignment]


def test_agent_hook_subclassing_and_unbound_logger():
    class _ParentHook(BaseAgentHook):
        name = "parent-hook"
        description = "Parent"
        execution_triggers = {
            AgentLifecycleEvent.ON_REGISTERED,
            AgentLifecycleEvent.ON_DEREGISTERED,
        }

    class _ChildHook(_ParentHook):
        name = "child-hook"

    assert _ParentHook.execution_triggers == frozenset(
        {AgentLifecycleEvent.ON_REGISTERED, AgentLifecycleEvent.ON_DEREGISTERED}
    )
    assert _ChildHook.execution_triggers == _ParentHook.execution_triggers

    unbound = _ChildHook(agent=MagicMock())
    with pytest.raises(RuntimeError):
        _ = unbound.logger


def test_agent_handler_validates_ordered_hooks_and_rejects_duplicates():
    class _FirstHook(BaseAgentHook):
        name = "first"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    class _SecondHook(BaseAgentHook):
        name = "second"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

    class _DuplicateFirstHook(BaseAgentHook):
        name = "first"
        execution_triggers = {AgentLifecycleEvent.ON_DELETED}

    class _BaseHandler(BaseAgentHandler):
        label = "tests.hooks.base"
        name = "Base Hook Handler"
        description = "Handler with ordered hooks."
        version = "0.1.0"
        compatible_framework_version = ">=0.1.0a1"
        authors = {"Test"}
        agent_type = "hook_base"
        hooks = [_FirstHook, _SecondHook]

    class _SubHandler(_BaseHandler):
        label = "tests.hooks.sub"
        name = "Sub Hook Handler"
        agent_type = "hook_sub"

    assert _BaseHandler.hooks == (_FirstHook, _SecondHook)
    assert _SubHandler.hooks == (_FirstHook, _SecondHook)

    with pytest.raises(DuplicateAgentHookNameError):

        class _DupHandler(BaseAgentHandler):
            label = "tests.hooks.dup"
            name = "Dup Handler"
            description = "Duplicate hook names."
            version = "0.1.0"
            compatible_framework_version = ">=0.1.0a1"
            authors = {"Test"}
            agent_type = "hook_dup"
            hooks = [_FirstHook, _DuplicateFirstHook]

    with pytest.raises(InvalidExtensionConfigurationParameterTypeError):

        class _InvalidHooksHandler(BaseAgentHandler):
            label = "tests.hooks.invalid"
            name = "Invalid Hooks Handler"
            description = "Invalid hook type."
            version = "0.1.0"
            compatible_framework_version = ">=0.1.0a1"
            authors = {"Test"}
            agent_type = "hook_invalid"
            hooks = ["not-a-hook"]  # type: ignore[list-item]

    with pytest.raises(InvalidExtensionConfigurationParameterTypeError):

        class _SetHooksHandler(BaseAgentHandler):
            label = "tests.hooks.set"
            name = "Set Hooks Handler"
            description = "Unordered set of hooks must be rejected."
            version = "0.1.0"
            compatible_framework_version = ">=0.1.0a1"
            authors = {"Test"}
            agent_type = "hook_set"
            hooks = {_FirstHook, _SecondHook}  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# Runtime lifecycle execution
# ---------------------------------------------------------------------------


async def test_on_registered_hooks_run_in_order_and_queue_task_before_return(
    harness: AgentHarness,
):
    call_order: list[str] = []

    class _PingCapability(BaseAgentCapability):
        name = "ping"
        description = "Simple ping capability."

    class _FirstHook(BaseAgentHook):
        name = "first"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            call_order.append(f"first:{event}")
            self.logger.debug("First hook ran for {}", self.agent)

    class _AutoTaskHook(BaseAgentHook):
        name = "auto-task"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            call_order.append(f"auto-task:{event}")
            await self.services.agents.task(
                agent_id=self.agent.agent_id,
                command="ping",
                arguments={},
            )

    harness.offer(_PingCapability)
    harness.agent_handler.hooks = (_FirstHook, _AutoTaskHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    agent = await harness.register_agent()

    # Both hooks completed in order before register returned, and the queued task
    # is immediately readable on the agent's first poll with no race condition.
    assert call_order == ["first:ON_REGISTERED", "auto-task:ON_REGISTERED"]
    msg = await harness.agents_service.get_next_task_message_sequential(
        agent_id=agent.agent_id,
        timeout=0,
    )
    assert isinstance(msg, TaskLaunchMessageModel)
    assert msg.command == "ping"

    await flush_background_tasks()
    assert len(harness.events.events_of_type(EventType.AGENT_REGISTERED)) == 1


async def test_on_registered_denial_rolls_back_agent_and_queued_tasks(
    harness: AgentHarness,
):
    ran: list[str] = []

    class _NoopCapability(BaseAgentCapability):
        name = "noop"
        description = "Noop."

    class _QueueTaskHook(BaseAgentHook):
        name = "queue-first"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("queue-first")
            await self.services.agents.task(
                agent_id=self.agent.agent_id,
                command="noop",
                arguments={},
            )

    class _DenyHook(BaseAgentHook):
        name = "sandbox-gate"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("sandbox-gate")
            raise SignalAgentRegistrationDeniedError(
                message="Rejected sandbox host.",
                detail={"reason": "sandbox"},
            )

    class _NeverRunsHook(BaseAgentHook):
        name = "never-runs"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("never-runs")

    harness.offer(_NoopCapability)
    harness.agent_handler.hooks = (_QueueTaskHook, _DenyHook, _NeverRunsHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    with pytest.raises(AgentRegistrationDeniedError) as exc_info:
        await harness.register_agent()

    assert "sandbox-gate" in exc_info.value.message
    assert "Rejected sandbox host." in exc_info.value.message
    assert exc_info.value.detail == {"reason": "sandbox"}
    assert ran == ["queue-first", "sandbox-gate"]
    assert harness.agents_service.get_all() == []

    # The task queued by the earlier hook must be stopped cleanly and AGENT_REGISTERED
    # must never be emitted.
    tasks = await harness.tasks_service.get_all()
    assert len(tasks) == 1
    finished = await harness.wait_for_terminal(tasks[0].task_id)
    assert finished.state is TaskState.ERRORED
    await flush_background_tasks()
    assert harness.events.events_of_type(EventType.AGENT_REGISTERED) == []


async def test_unexpected_hook_exception_is_isolated(harness: AgentHarness):
    ran: list[str] = []

    class _CrashingHook(BaseAgentHook):
        name = "crash"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("crash")
            raise RuntimeError("unexpected hook bug")

    class _SurvivorHook(BaseAgentHook):
        name = "survivor"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("survivor")

    harness.agent_handler.hooks = (_CrashingHook, _SurvivorHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    agent = await harness.register_agent()
    await flush_background_tasks()

    assert ran == ["crash", "survivor"]
    assert harness.agents_service.get(agent_id=agent.agent_id) is agent
    assert len(harness.events.events_of_type(EventType.AGENT_REGISTERED)) == 1


async def test_checked_in_deregistered_and_deleted_hooks(harness: AgentHarness):
    observed: list[tuple[uuid.UUID, AgentLifecycleEvent]] = []
    checked_in_done = asyncio.Event()

    class _CheckInHook(BaseAgentHook):
        name = "on-checkin"
        execution_triggers = {AgentLifecycleEvent.ON_CHECKED_IN}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            observed.append((self.agent.agent_id, event))
            checked_in_done.set()

    class _RemovalHook(BaseAgentHook):
        name = "on-removal"
        execution_triggers = {
            AgentLifecycleEvent.ON_DEREGISTERED,
            AgentLifecycleEvent.ON_DELETED,
        }

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            observed.append((self.agent.agent_id, event))
            # Raising AgentRegistrationDeniedError outside ON_REGISTERED must be
            # isolated rather than breaking deregistration/deletion.
            if event is AgentLifecycleEvent.ON_DEREGISTERED:
                raise SignalAgentRegistrationDeniedError(message="too late")

    harness.agent_handler.hooks = (_CheckInHook, _RemovalHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    first = await harness.register_agent()
    second = await harness.register_agent()

    # ON_CHECKED_IN runs in the background without blocking check_in.
    harness.agents_service.check_in(agent_id=first.agent_id)
    await asyncio.wait_for(checked_in_done.wait(), timeout=5)

    # ON_DEREGISTERED and ON_DELETED run inline and pass the exact triggering event.
    await harness.agents_service.deregister(agent_id=first.agent_id)
    await harness.agents_service.delete(agent_id=second.agent_id)

    assert observed == [
        (first.agent_id, AgentLifecycleEvent.ON_CHECKED_IN),
        (first.agent_id, AgentLifecycleEvent.ON_DEREGISTERED),
        (second.agent_id, AgentLifecycleEvent.ON_DELETED),
    ]


async def test_hanging_and_self_cancelling_hooks_are_bounded_and_isolated(
    harness: AgentHarness,
):
    ran: list[str] = []

    class _HangingHook(BaseAgentHook):
        name = "hanging"
        execution_triggers = {
            AgentLifecycleEvent.ON_REGISTERED,
            AgentLifecycleEvent.ON_DEREGISTERED,
        }

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append(f"hanging:{event}")
            await asyncio.Event().wait()

    class _SelfCancellingHook(BaseAgentHook):
        name = "self-cancelling"
        execution_triggers = {AgentLifecycleEvent.ON_DEREGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("self-cancelling")
            inner = asyncio.create_task(asyncio.Event().wait())
            inner.cancel()
            await inner

    class _AfterHook(BaseAgentHook):
        name = "after"
        execution_triggers = {
            AgentLifecycleEvent.ON_REGISTERED,
            AgentLifecycleEvent.ON_DEREGISTERED,
        }

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append(f"after:{event}")

    harness.agents_service._extension_timeouts = ExtensionTimeoutsConfigModel(
        agent_hook=0.05
    )
    harness.agent_handler.hooks = (_HangingHook, _SelfCancellingHook, _AfterHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    agent = await harness.register_agent()
    await flush_background_tasks()
    assert len(harness.events.events_of_type(EventType.AGENT_REGISTERED)) == 1

    await harness.agents_service.deregister(agent_id=agent.agent_id)
    await flush_background_tasks()
    assert len(harness.events.events_of_type(EventType.AGENT_DEREGISTERED)) == 1
    assert ran == [
        "hanging:ON_REGISTERED",
        "after:ON_REGISTERED",
        "hanging:ON_DEREGISTERED",
        "self-cancelling",
        "after:ON_DEREGISTERED",
    ]


async def test_caller_cancellation_during_on_registered_rolls_back(
    harness: AgentHarness,
):
    hook_entered = asyncio.Event()

    class _NoopCapability(BaseAgentCapability):
        name = "noop"
        description = "Noop."

    class _QueueThenWaitHook(BaseAgentHook):
        name = "queue-then-wait"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            await self.services.agents.task(
                agent_id=self.agent.agent_id,
                command="noop",
                arguments={},
            )
            hook_entered.set()
            await asyncio.Event().wait()

    harness.offer(_NoopCapability)
    harness.agent_handler.hooks = (_QueueThenWaitHook,)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    reg_task = asyncio.create_task(harness.register_agent())
    await asyncio.wait_for(hook_entered.wait(), timeout=5)
    reg_task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await reg_task

    assert harness.agents_service.get_all() == []
    tasks = await harness.tasks_service.get_all()
    assert len(tasks) == 1
    finished = await harness.wait_for_terminal(tasks[0].task_id)
    assert finished.state is TaskState.ERRORED
    await flush_background_tasks()
    assert harness.events.events_of_type(EventType.AGENT_REGISTERED) == []


async def test_agent_removed_during_on_registered_is_not_announced(
    harness: AgentHarness,
):
    ran: list[str] = []

    class _SelfDeletingHook(BaseAgentHook):
        name = "self-delete"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("self-delete")
            await self.services.agents.delete(agent_id=self.agent.agent_id)

    class _ShouldNotRunHook(BaseAgentHook):
        name = "after-delete"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            ran.append("after-delete")

    harness.agent_handler.hooks = (_SelfDeletingHook, _ShouldNotRunHook)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    with pytest.raises(AgentRegistrationDeniedError, match="removed before"):
        await harness.register_agent()

    await flush_background_tasks()
    assert ran == ["self-delete"]
    assert harness.agents_service.get_all() == []
    assert harness.events.events_of_type(EventType.AGENT_REGISTERED) == []


async def test_a_denial_of_another_agent_does_not_deny_the_one_that_registered_it(
    harness: AgentHarness,
):
    denied: list[str] = []

    class _RegisterAnotherHook(BaseAgentHook):
        name = "register-another"
        execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            if len(harness.agents_service.get_all()) > 1:
                denied.append(str(self.agent.agent_id))
                raise SignalAgentRegistrationDeniedError(message="Only one.")
            await harness.register_agent()

    harness.agent_handler.hooks = (_RegisterAnotherHook,)

    agent = await harness.register_agent()

    assert len(denied) == 1
    assert harness.agents_service.get_all() == [agent]


async def test_on_checked_in_hooks_coalesce_and_cancel_on_removal(
    harness: AgentHarness,
):
    started = asyncio.Event()
    cancelled = asyncio.Event()
    run_count = 0

    class _SlowCheckInHook(BaseAgentHook):
        name = "slow-checkin"
        execution_triggers = {AgentLifecycleEvent.ON_CHECKED_IN}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            nonlocal run_count
            run_count += 1
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    harness.agent_handler.hooks = (_SlowCheckInHook,)
    harness.agent_handler._services = make_extension_services(
        agents=harness.agents_service,
    )

    agent = await harness.register_agent()

    # Rapid check-ins while one run is in flight do not pile up.
    for _ in range(10):
        harness.agents_service.check_in(agent_id=agent.agent_id)
    await asyncio.wait_for(started.wait(), timeout=5)
    await asyncio.sleep(0.02)
    assert run_count == 1

    # Deregistering the agent cancels the in-flight check-in hook.
    await harness.agents_service.deregister(agent_id=agent.agent_id)
    await asyncio.wait_for(cancelled.wait(), timeout=5)


# Removing an agent cancels its check-in hooks and its capabilities, and either can be the
# one that removes it.
@pytest.mark.parametrize("operation", ["deregister", "delete"])
@pytest.mark.parametrize("caller", ["check-in hook", "capability"])
async def test_an_agent_removed_by_its_own_hook_or_capability_is_removed_completely(
    harness: AgentHarness, operation: str, caller: str
):
    removal_hook_done = asyncio.Event()

    async def remove(agent) -> None:
        await getattr(harness.agents_service, operation)(agent_id=agent.agent_id)

    class _RemovingCheckInHook(BaseAgentHook):
        name = "removing"
        execution_triggers = {AgentLifecycleEvent.ON_CHECKED_IN}

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            if caller == "check-in hook":
                await remove(agent=self.agent)

    class _RemovingCapability(BaseAgentCapability):
        name = "remove"
        description = "Removes its own agent."

        async def on_execute(self) -> None:
            await remove(agent=self.agent)

    class _RemovalHook(BaseAgentHook):
        name = "on-removal"
        execution_triggers = {
            AgentLifecycleEvent.ON_DEREGISTERED,
            AgentLifecycleEvent.ON_DELETED,
        }

        async def on_execute(self, event: AgentLifecycleEvent) -> None:
            await asyncio.sleep(0.01)
            removal_hook_done.set()

    harness.offer(_RemovingCapability)
    harness.agent_handler.hooks = (_RemovingCheckInHook, _RemovalHook)
    agent = await harness.register_agent()

    if caller == "check-in hook":
        harness.agents_service.check_in(agent_id=agent.agent_id)
    else:
        await harness.agents_service.task(
            agent_id=agent.agent_id, command="remove", arguments={}
        )

    await asyncio.wait_for(removal_hook_done.wait(), timeout=5)
    assert await wait_for_background_tasks(timeout=5) == set()
    event_type = (
        EventType.AGENT_DEREGISTERED
        if operation == "deregister"
        else EventType.AGENT_DELETED
    )
    assert len(harness.events.events_of_type(event_type)) == 1
    assert harness.agents_service.get_all() == []


# ---------------------------------------------------------------------------
# End-to-end session-level staging (BaseAgentHook + StagingService + Capability)
# ---------------------------------------------------------------------------


async def test_session_based_auto_staging_end_to_end(tmp_path: pathlib.Path):
    engine = await create_in_memory_test_engine()
    try:
        session_factory = create_session_factory(engine=engine)
        events = RecordingEventsService()

        payloads_dir = tmp_path / "payloads"
        assets_dir = tmp_path / "assets"
        payloads_dir.mkdir()
        assets_dir.mkdir()

        repo_db = RepositoryDatabase(session_factory=session_factory)
        payloads_repo = RepositoryService(
            repository_directory_path=payloads_dir,
            repository_database=repo_db,
            repository_name=RepositoryName.PAYLOADS,
        )
        assets_repo = RepositoryService(
            repository_directory_path=assets_dir,
            repository_database=repo_db,
            repository_name=RepositoryName.ASSETS,
        )

        stager_template = MagicMock(spec=BaseAgentTemplate)
        stager_template.label = "test.stager.template"
        stager_template.name = "Test Stager Template"
        stager_template.agent_type = "test_stager"
        stager_template.create_agent_generator.side_effect = lambda parameters: (
            SimpleNamespace(parameters=dict(parameters or {}))
        )

        agent_templates_service = MagicMock(spec=AgentTemplatesService)
        agent_templates_service.get.return_value = stager_template
        agent_templates_service.get_by_label.return_value = stager_template

        payloads_service = PayloadsService(
            events_service=events,
            repository_service=payloads_repo,
            agent_templates_service=agent_templates_service,
        )
        assets_service = AssetsService(
            events_service=events,
            repository_service=assets_repo,
            user_accounts_service=MagicMock(spec=UserAccountsService),
        )

        class _StagingTestListener(BaseListener):
            async def on_running(self) -> None:
                await self.stop_event.wait()

        class _StagingTestListenerTemplate(BaseListenerTemplate):
            label = "tests.hooks.staging_listener"
            name = "Test Staging Listener"
            description = "Minimal listener template for session staging test."
            version = "0.1.0"
            compatible_framework_version = ">=0.1.0a1"
            authors = {"Test"}
            listener = _StagingTestListener
            listener_type = "test_staging"

            def resolve_listener_endpoint(self, parameters) -> str:
                return "test://127.0.0.1:0"

        listener_template = _StagingTestListenerTemplate()
        listener_template._services = make_extension_services()
        listener_templates_service = MagicMock()
        listener_templates_service.get.return_value = listener_template
        listeners_service = ListenersService(
            listener_templates_service=listener_templates_service,
            events_service=events,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        )
        listener = listeners_service.create(
            listener_template_id=uuid.uuid4(),
            parameters={},
        )
        listener_id = listener.listener_id
        staging_service = StagingService(
            events_service=events,
            payloads_service=payloads_service,
            assets_service=assets_service,
            listeners_service=listeners_service,
            stages_database=StagesDatabase(session_factory=session_factory),
        )

        channels_service = ChannelsService(events_service=events)
        tasks_service = TasksService(
            events_service=events,
            tasks_database=TasksDatabase(session_factory=session_factory),
            channels_service=channels_service,
        )
        task_execution_service = TaskExecutionService(
            events_service=events,
            tasks_service=tasks_service,
            channels_service=channels_service,
        )

        class _StageCapability(BaseAgentCapability):
            name = "stage"
            description = "Deliver a hosted stage to the stager agent."
            options = {
                SingleValueOption(
                    name="stage_id",
                    description="ID of the stage to deliver.",
                    value_type=str,
                    required=True,
                ),
            }

            async def on_launch(
                self, task_launch_message: TaskLaunchMessageModel
            ) -> TaskLaunchMessageModel:
                async with await self.services.staging.consume(
                    identifier=task_launch_message.arguments["stage_id"],
                ) as delivery:
                    task_launch_message.payload = await delivery.to_payload()
                return task_launch_message

        class _AutoStageHook(BaseAgentHook):
            name = "auto-stage"
            execution_triggers = {AgentLifecycleEvent.ON_REGISTERED}

            async def on_execute(self, event: AgentLifecycleEvent) -> None:
                assert self.agent.payload_id is not None
                payload = self.services.payloads.get(resource_id=self.agent.payload_id)
                stage_id = payload.data["payload_data"]["stage_id"]
                await self.services.agents.task(
                    agent_id=self.agent.agent_id,
                    command="stage",
                    arguments={"stage_id": stage_id},
                )

        class _StagerHandler(BaseAgentHandler):
            label = "tests.staging.stager_handler"
            name = "Test Stager Handler"
            description = "Stager handler for end-to-end session staging test."
            version = "0.1.0"
            compatible_framework_version = ">=0.1.0a1"
            authors = {"Test"}
            agent_type = "test_stager"
            capabilities = {_StageCapability}
            hooks = [_AutoStageHook]

        handler = _StagerHandler()
        agent_handlers_service = MagicMock()
        agent_handlers_service.get_by_agent_type.return_value = handler
        agents_service = AgentsService(
            events_service=events,
            task_execution_service=task_execution_service,
            listeners_service=listeners_service,
            payloads_service=payloads_service,
            agent_handlers_service=agent_handlers_service,
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        )
        handler._services = make_extension_services(
            agents=agents_service,
            payloads=payloads_service,
            staging=staging_service,
        )

        # 1. Create Stage-1 asset and host it as a one-shot stage.
        stage1_bytes = b"STAGE_1_FULL_AGENT_BINARY" * 1024
        stage1_asset = await assets_service.create_file(
            content=stage1_bytes,
            name="eula_full.bin",
        )
        stage = await staging_service.create(
            source_type=StageSourceType.ASSET,
            resource_id=stage1_asset.resource_id,
            max_downloads=1,
        )

        # 2. Build Stage-0 stager payload pre-bound to that stage_id via payload_data.
        reserved_id = payloads_service.reserve_id()
        stager_payload = await payloads_service.create_file(
            agent_template_id=uuid.uuid4(),
            build_parameters={},
            content=b"tiny-stager",
            payload_data={"stage_id": str(stage.stage_id)},
            resource_id=reserved_id,
            name="stager.py",
        )

        # 3. Stage 0 calls back with its payload_id; ON_REGISTERED queues `stage`.
        stage0_agent = await agents_service.register(
            listener_id=listener_id,
            registration_message=RegistrationMessageModel(
                payload_id=stager_payload.resource_id,
            ),
        )

        # 4. Stage 0 immediately pulls the `stage` task with the Stage-1 payload bytes.
        launch = await agents_service.get_next_task_message_sequential(
            agent_id=stage0_agent.agent_id,
            timeout=5,
        )
        assert isinstance(launch, TaskLaunchMessageModel)
        assert launch.command == "stage"
        assert launch.payload is not None
        assert launch.payload.filename == "eula_full.bin"
        assert await launch.payload.read() == stage1_bytes

        # 5. Burn-after-read stage is now EXHAUSTED; clean up Stage 0.
        stage = await staging_service.get(stage_id=stage.stage_id)
        assert stage.download_count == 1
        assert stage.status is StageStatus.EXHAUSTED
        await agents_service.deregister(agent_id=stage0_agent.agent_id)
    finally:
        await engine.dispose()
