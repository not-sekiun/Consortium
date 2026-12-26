import asyncio
import uuid
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import JsonValue

from consortium.framework.agents.agent_message_models import TaskOutputMessageModel
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotCancellableError,
    TaskNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.agent_outboxes import AgentOutboxes
from consortium.server.objects.agent_tasking import resolve_tasking
from consortium.server.objects.task_execution import (
    TaskExecution,
    contains_database_error,
)
from consortium.server.objects.task_outcome import (
    outcome_of_agent_removal,
    outcome_of_cancellation,
    outcome_of_server_shutdown,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.tasks_service import TasksService
from consortium.server.utils.uuid_utils import canonicalize_uuid

if TYPE_CHECKING:
    from consortium.server.objects.agent_objects import Agent
    from consortium.server.objects.task_objects import Task


# Runs tasks. Holds everything about them that only exists while the server is running:
# one execution per unfinished task, and the messages waiting for each agent. What
# happened to a task is recorded by TasksService, which knows nothing of this.
class TaskExecutionService:
    def __init__(
        self,
        events_service: EventsService,
        tasks_service: TasksService,
    ) -> None:
        self._events_service = events_service
        self._tasks_service = tasks_service
        self._executions: dict[uuid.UUID, TaskExecution] = {}
        self._outboxes: dict[uuid.UUID, AgentOutboxes] = {}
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

    async def submit_task(
        self,
        agent: Agent,
        command: str,
        arguments: dict[str, JsonValue],
    ) -> Task:
        # Validation runs before anything is stored, so a rejected tasking leaves nothing
        # behind.
        agent_capability, resolved_arguments = resolve_tasking(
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
        execution_run.add_done_callback(self._execution_runs.discard)

        return await execution.wait_until_created()

    async def _run(self, execution: TaskExecution) -> None:
        try:
            await execution.run()
        except Exception as exc:
            # The outcome is saved by now, so only its announcement can have failed. A
            # database error carries the parameters bound to the query, so its chain is
            # kept off the log.
            self._logger.opt(
                exception=None if contains_database_error(exc) else exc
            ).critical(
                "Failed to announce the completion of task {}. {}: {}",
                execution.task_id,
                type(exc).__name__,
                exc,
            )
        finally:
            del self._executions[execution.task_id]

    async def cancel_task(self, task_id: str | uuid.UUID) -> None:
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
        if execution is None or execution.is_finished:
            # No cancellable execution: the task is finished (its outcome saved and only
            # its announcement left), deleted, or never existed. A finished row is
            # reported as not cancellable.
            finished = await self._tasks_service.find_task(task_id=task_id)
            if finished is not None:
                raise TaskNotCancellableError(
                    task_str=str(finished), state=finished.state
                )
            raise TaskNotFoundError(task_id=str(task_id))
        execution.stop(outcome=outcome_of_cancellation())
        self._logger.info("Requested cancellation of task {}", execution.task_id)

    # Ends every unfinished task, and any submitted from now on. What has not ended after
    # `timeout` seconds is abandoned: the next start of the server ends its record.
    async def stop_all_tasks(self, timeout: float) -> None:
        self._shutting_down = True
        for execution in self._executions.values():
            execution.stop(
                outcome=outcome_of_server_shutdown(
                    capability_name=execution.capability_name
                )
            )
        if not self._execution_runs:
            return
        _, still_running = await asyncio.wait(self._execution_runs, timeout=timeout)
        for execution_run in still_running:
            execution_run.cancel()
        if still_running:
            self._logger.warning(
                "{} task(s) did not end within {} seconds and were abandoned.",
                len(still_running),
                timeout,
            )

    async def stop_tasks_of_removed_agent(
        self, agent: Agent, error_message: str
    ) -> None:
        for execution in self._executions.values():
            if execution.agent is agent:
                execution.stop(
                    outcome=outcome_of_agent_removal(
                        capability_name=execution.capability_name,
                        agent_id=agent.agent_id,
                        error_message=error_message,
                    )
                )
        # Nothing can collect these once the agent is gone.
        outboxes = self._outboxes.pop(agent.agent_id, None)
        if outboxes is not None:
            await outboxes.close()

    # A task counts as running from the moment its agent collected the launch message
    # until its capability is done.
    def _find_running(
        self, agent: Agent, task_id: str | uuid.UUID
    ) -> TaskExecution | None:
        canonical_task_id = canonicalize_uuid(value=task_id)
        if canonical_task_id is None:
            return None
        execution = self._executions.get(uuid.UUID(canonical_task_id))
        if (
            execution is None
            or execution.agent is not agent
            or not execution.outbox.launch_delivered
        ):
            return None
        return execution

    async def dispatch_task_output_message(
        self,
        agent: Agent,
        task_output_message: TaskOutputMessageModel,
    ) -> bool:
        # Results can arrive late: the task may have finished or been deleted between
        # being tasked and the agent posting its result. That is a benign lifecycle race
        # rather than a caller error, so the result is logged and dropped.
        execution = self._find_running(agent=agent, task_id=task_output_message.task_id)
        try:
            if execution is None:
                raise asyncio.QueueShutDown
            await execution.inbox.put(task_message=task_output_message)
            return True
        except asyncio.QueueShutDown:
            self._logger.warning(
                "Agent {} sent a task output message for task {}, which it is not "
                "running. The message was dropped.",
                agent,
                task_output_message.task_id,
            )
            return False
