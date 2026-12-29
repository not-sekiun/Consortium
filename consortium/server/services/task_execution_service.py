import asyncio
import copy
import uuid
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import JsonValue

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.agents.agent_message_models import TaskOutputMessageModel
from consortium.framework.framework_exceptions.options_framework_exceptions import (
    OptionValueValidationError as OptionValueValidationFrameworkError,
)
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentCapabilityNotFoundError,
    AgentCapabilityNotSupportedError,
    AgentCapabilityOptionNotFoundError,
    AgentCapabilityOptionValueValidationError,
    AgentCapabilityValidatingFunctionError,
    MissingRequiredAgentCapabilityOptionError,
)
from consortium.framework.service_exceptions.tasks_service_exceptions import (
    TaskNotCancellableError,
    TaskNotFoundError,
)
from consortium.framework.signal_exceptions.options_signal_exceptions import (
    OptionValueValidationError as OptionValueValidationSignalError,
)
from consortium.server.objects.agent_outboxes import AgentOutboxes
from consortium.server.objects.task_execution import TaskExecution
from consortium.server.objects.task_outcome import (
    outcome_of_agent_removal,
    outcome_of_cancellation,
    outcome_of_server_shutdown,
)
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.events_service import EventsService
from consortium.server.services.tasks_service import TasksService
from consortium.server.utils.background_task_utils import run_async_background_task
from consortium.server.utils.uuid_utils import canonicalize_uuid

if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentCapability
    from consortium.framework.objects.task_objects import Task
    from consortium.server.objects.agent_objects import Agent

# Seconds given to abandoned executions to unwind once their save retries are aborted
# and their tasks are cancelled during shutdown.
_ABANDON_UNWIND_TIMEOUT_SECONDS = 1.0


# Turns a command and its arguments into the capability to run and its complete argument
# set, or raises the object error saying why the tasking is invalid. The arguments passed
# in are never mutated.
def _resolve_tasking(
    agent: Agent,
    command: str,
    arguments: dict[str, JsonValue],
) -> tuple[type[BaseAgentCapability], dict[str, JsonValue]]:
    if command not in agent.agent_handler.capabilities:
        raise AgentCapabilityNotFoundError(
            command=command,
            agent_str=str(agent),
            agent_type_str=agent.agent_type,
        )
    if command not in agent.supported_capabilities:
        raise AgentCapabilityNotSupportedError(
            command=command,
            agent_str=str(agent),
            agent_type_str=agent.agent_type,
        )

    agent_capability = agent.agent_handler.capabilities[command]

    # Check for missing required options before filling in defaults, so that a
    # required option with default_value=None is caught rather than silently
    # accepted. This mirrors the ordering the listener and agent template option
    # resolution uses.
    for option_name, option in agent_capability.options.items():
        if (
            option.required
            and option.default_value is None
            and option_name not in arguments
        ):
            raise MissingRequiredAgentCapabilityOptionError(
                agent_str=str(agent),
                agent_capability_name=agent_capability.name,
                option_name=option_name,
            )

    # Fill in default option values for options that were not provided in the
    # arguments dictionary. For options that do not have a default value
    # they fill in as `None`. Copied, as a validating function or the capability may
    # change them.
    resolved_arguments: dict[str, JsonValue] = copy.deepcopy(arguments)
    for option_name, option in agent_capability.options.items():
        if option_name not in resolved_arguments:
            resolved_arguments[option_name] = copy.deepcopy(option.default_value)

    # Validate entire constructed argument set.
    for option_name, value in resolved_arguments.items():
        if option_name not in agent_capability.options:
            raise AgentCapabilityOptionNotFoundError(
                command=agent_capability.name,
                option_name=option_name,
                agent_str=str(agent),
                agent_type_str=agent.agent_type,
            )
        try:
            option = agent_capability.options[option_name]
            # Allow `None` only for optional options without a concrete default
            if value is None and not option.required and option.default_value is None:
                continue
            option.validate_value(value)
        except OptionValueValidationFrameworkError as exc:
            raise AgentCapabilityOptionValueValidationError(
                option_name=option_name,
                option_value=value,
                agent_str=str(agent),
                error_message=str(exc),
                detail=exc.detail,
            ) from None

    # Run validation function on the entire set of arguments if one was provided.
    if agent_capability.validating_function:
        try:
            agent_capability.validating_function(resolved_arguments)
        except OptionValueValidationSignalError as exc:
            raise AgentCapabilityValidatingFunctionError(
                agent_str=str(agent),
                command=agent_capability.name,
                error_message=exc.message,
                detail=exc.detail,
            ) from None

    return agent_capability, resolved_arguments


# Runs tasks. Holds everything about them that only exists while the server is running:
# one execution per unfinished task, and the messages waiting for each agent. What
# happened to a task is recorded by TasksService, which knows nothing of this.
class TaskExecutionService:
    def __init__(
        self,
        events_service: EventsService,
        tasks_service: TasksService,
        channels_service: ChannelsService,
    ) -> None:
        self._events_service = events_service
        self._tasks_service = tasks_service
        self._channels_service = channels_service
        self._executions: dict[uuid.UUID, TaskExecution] = {}
        self._outboxes: dict[uuid.UUID, AgentOutboxes] = {}
        # The channels that the finished tasks of each agent left readable. They go with
        # the agent, unless their task is deleted first.
        self._finished_channel_ids: dict[uuid.UUID, list[uuid.UUID]] = {}
        # The event loop only holds its tasks weakly. Kept apart from the server's
        # background tasks, which shutdown waits for: an execution can last for days, so
        # shutdown stops it instead.
        self._execution_runs: set[asyncio.Task] = set()
        self._shutting_down = False
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "Task Execution Service"

    def __repr__(self) -> str:
        return "TaskExecutionService()"

    def get_outboxes(self, agent_id: uuid.UUID) -> AgentOutboxes:
        outboxes = self._outboxes.get(agent_id)
        if outboxes is None:
            outboxes = self._outboxes[agent_id] = AgentOutboxes(
                agent_id=agent_id,
                tasks_service=self._tasks_service,
            )
        return outboxes

    # Takes the agent itself, as the capability runs with it and with its handler. It cannot
    # be looked up here: AgentsService is built on top of this service.
    async def submit(
        self,
        agent: Agent,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> Task:
        # Validation runs before anything is stored, so a rejected tasking leaves nothing
        # behind.
        agent_capability, resolved_arguments = _resolve_tasking(
            agent=agent,
            command=command,
            arguments=arguments,
        )
        outboxes = self.get_outboxes(agent_id=agent.agent_id)
        execution = TaskExecution(
            agent=agent,
            agent_capability=agent_capability,
            arguments=resolved_arguments,
            outbox_activity=outboxes.activity,
            events_service=self._events_service,
            tasks_service=self._tasks_service,
            channels_service=self._channels_service,
        )
        # Registered before anything is awaited: whoever looked the agent up just now is
        # guaranteed that removing it afterwards finds and stops this execution.
        self._executions[execution.task_id] = execution
        outboxes.add(task_id=execution.task_id, outbox=execution.outbox)
        if self._shutting_down:
            # A plugin can task an agent until it is stopped itself. Its task is recorded
            # but never run.
            execution.stop(
                outcome=outcome_of_server_shutdown(
                    capability_name=execution.capability_name
                )
            )
        execution_run = asyncio.create_task(self._run(execution=execution))
        self._execution_runs.add(execution_run)
        execution_run.add_done_callback(
            lambda task: self._on_execution_run_done(
                execution=execution, execution_run=task
            )
        )

        return await execution.wait_until_created()

    def _on_execution_run_done(
        self, execution: TaskExecution, execution_run: asyncio.Task
    ) -> None:
        self._execution_runs.discard(execution_run)
        # If `execution_run` was cancelled before `_run()` entered `try:`, settle
        # creation and clean up its registration synchronously so submitters and
        # sequential readers never stall.
        if execution.cancel_if_unstarted():
            self._executions.pop(execution.task_id, None)
            outboxes = self._outboxes.get(execution.agent.agent_id)
            if outboxes is not None:
                outboxes.remove(task_id=execution.task_id)
            execution.dispose_channels()
            run_async_background_task(
                coroutine=execution.close_queues(discard_outbox=True)
            )

    async def _run(self, execution: TaskExecution) -> None:
        try:
            await execution.run()
        except Exception as exc:
            self._logger.opt(exception=exc).critical(
                "Execution of task {} failed unexpectedly. {}: {}",
                execution.task_id,
                type(exc).__name__,
                exc,
            )
        finally:
            self._executions.pop(execution.task_id, None)
            agent_id = execution.agent.agent_id
            outboxes = self._outboxes.get(agent_id)
            if outboxes is None:
                # The agent was removed while the task was still running.
                execution.dispose_channels()
            else:
                if execution.outbox.is_at_end_of_stream():
                    outboxes.remove(task_id=execution.task_id)
                self._finished_channel_ids.setdefault(agent_id, []).extend(
                    channel.channel_id
                    for channel in execution.channels.values()
                    if not channel.is_disposed
                )

    async def cancel(self, task_id: str | uuid.UUID) -> None:
        """Cancels a queued or running task so it ends as CANCELLED.

        The task's capability is stopped and the task ends shortly after this returns. A
        result the capability produced before the cancellation request still wins.

        Args:
            task_id: The ID of the task to cancel.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TaskNotCancellableError: If the task has already finished.
            TasksDatabaseError: If looking the task up fails.
        """
        canonical_task_id = canonicalize_uuid(value=task_id)
        execution = (
            None
            if canonical_task_id is None
            else self._executions.get(uuid.UUID(canonical_task_id))
        )
        if execution is None:
            # No cancellable execution: the task is finished, deleted, or never existed.
            # A finished row is reported as not cancellable.
            finished = await self._tasks_service.find(task_id=task_id)
            if finished is not None:
                raise TaskNotCancellableError(
                    task_str=str(finished), state=finished.state
                )
            raise TaskNotFoundError(task_id=str(task_id))
        execution.stop(outcome=outcome_of_cancellation())
        self._logger.info("Requested cancellation of task {}", execution.task_id)

    # Ends every unfinished task, and any submitted from now on. What has not ended after
    # `timeout` seconds is abandoned: the next start of the server ends its record.
    async def stop_all(self, timeout: float) -> None:
        self._shutting_down = True
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout

        while True:
            for execution in list(self._executions.values()):
                execution.stop(
                    outcome=outcome_of_server_shutdown(
                        capability_name=execution.capability_name
                    )
                )
            pending = set(self._execution_runs)
            if not pending:
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            _, still_running = await asyncio.wait(pending, timeout=remaining)
            if still_running:
                break

        still_running = set(self._execution_runs)
        if not still_running:
            return
        for execution in list(self._executions.values()):
            execution.abort_save()
        for execution_run in still_running:
            execution_run.cancel()
        self._logger.warning(
            "{} task(s) did not end within {} seconds and were abandoned.",
            len(still_running),
            timeout,
        )
        await asyncio.wait(still_running, timeout=_ABANDON_UNWIND_TIMEOUT_SECONDS)

    async def stop_for_removed_agent(
        self, agent_id: uuid.UUID, error_message: str
    ) -> None:
        for execution in self._executions.values():
            if execution.agent.agent_id == agent_id:
                execution.stop(
                    outcome=outcome_of_agent_removal(
                        capability_name=execution.capability_name,
                        agent_id=agent_id,
                        error_message=error_message,
                    )
                )
        # Nothing can collect these once the agent is gone.
        outboxes = self._outboxes.pop(agent_id, None)
        for channel_id in self._finished_channel_ids.pop(agent_id, []):
            if self._channels_service.find(channel_id=channel_id) is not None:
                self._channels_service.dispose(channel_id=channel_id)
        if outboxes is not None:
            await outboxes.close()

    # A task counts as running from the moment its agent collected the launch message
    # until its capability is done.
    def _find_running_execution(
        self, agent_id: uuid.UUID, task_id: str | uuid.UUID
    ) -> TaskExecution | None:
        canonical_task_id = canonicalize_uuid(value=task_id)
        if canonical_task_id is None:
            return None
        execution = self._executions.get(uuid.UUID(canonical_task_id))
        if (
            execution is None
            or execution.agent.agent_id != agent_id
            or not execution.outbox.launch_delivered
        ):
            return None
        return execution

    async def submit_task_message(
        self,
        agent_id: uuid.UUID,
        task_output_message: TaskOutputMessageModel,
    ) -> bool:
        # Results can arrive late: the task may have finished or been deleted between
        # being tasked and the agent posting its result. That is a benign lifecycle race
        # rather than a caller error, so the result is logged and dropped.
        execution = self._find_running_execution(
            agent_id=agent_id, task_id=task_output_message.task_id
        )
        try:
            if execution is None:
                raise asyncio.QueueShutDown
            await execution.inbox.put(task_message=task_output_message)
            return True
        except asyncio.QueueShutDown:
            self._logger.warning(
                "Agent {} sent a task output message for task {}, which it is not "
                "running. The message was dropped.",
                agent_id,
                task_output_message.task_id,
            )
            return False
