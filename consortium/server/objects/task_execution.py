import asyncio
import itertools
import uuid
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventType, TaskState
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.extensions import construct_bound
from consortium.framework.agents._resource_limits import QUEUE_MEMORY_LIMIT
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import TaskLaunchMessageModel
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.agents.base_agent_capability import AgentCapabilityPhase
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityFatalError,
)
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError as AgentCapabilityExecutionSignalError,
    AgentCapabilityLaunchError as AgentCapabilityLaunchSignalError,
)
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotFoundError,
    TasksDatabaseError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.task_outcome import (
    TaskOutcome,
    outcome_of_error,
    outcome_of_result,
)
from consortium.server.utils.background_task_utils import run_async_background_task

if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentCapability
    from consortium.server.database.tasks_database import TaskCompletionResult
    from consortium.server.objects.agent_objects import Agent
    from consortium.server.objects.task_objects import Task
    from consortium.server.services.events_service import EventsService
    from consortium.server.services.tasks_service import TasksService

# Seconds a capability gets to clean up once it is told to stop. After that its task ends
# without it.
_STOP_GRACE_PERIOD = 5.0
# Seconds between attempts to save a task's outcome. A short database outage must not cost
# a finished task its result.
_SAVE_RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0)
# Once those run out, saving is retried at this interval until it works: giving up would
# leave an unfinished task that nothing is running.
_SAVE_FALLBACK_RETRY_DELAY = 30.0


def contains_database_error(exc: BaseException) -> bool:
    # Whether `exc` is or wraps a database error, including inside groups.
    stack: list[BaseException] = [exc]
    seen: set[int] = set()
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, (BaseDatabaseError, TasksDatabaseError)):
            return True
        if isinstance(current, BaseExceptionGroup):
            stack.extend(current.exceptions)
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)
    return False


# One task from submission to its saved outcome. `run` is the only thing that finishes the
# task, whatever ends it: the capability returning or failing, a stop, or a defect. That
# leaves nothing to race over, and a task is only ever unfinished while `run` is running.
# It is also the only thing that announces the task and that closes its queues.
class TaskExecution:
    def __init__(
        self,
        agent: Agent,
        agent_capability: type[BaseAgentCapability],
        arguments: dict[str, JsonValue],
        outbox_activity: asyncio.Condition,
        events_service: EventsService,
        tasks_service: TasksService,
    ) -> None:
        self.task_id = uuid.uuid4()
        self.agent = agent
        self.capability_name = agent_capability.name
        # Each direction gets the same budget. It bounds one task, not the server.
        self.inbox = TaskMessagesQueue(maximum_memory_size=QUEUE_MEMORY_LIMIT)
        self.outbox = TaskMessagesQueue(
            maximum_memory_size=QUEUE_MEMORY_LIMIT,
            queue_activity_notifier=outbox_activity,
        )
        self._agent_capability = agent_capability
        self._arguments = arguments
        self._events_service = events_service
        self._tasks_service = tasks_service
        self._created: asyncio.Future[Task] = asyncio.get_running_loop().create_future()
        self._stop_outcome: TaskOutcome | None = None
        self._stop_requested = asyncio.Event()
        self._finished = False

    @property
    def is_finished(self) -> bool:
        # True once the outcome has been saved. The task is terminal from here, so a
        # cancellation arriving during the announcement that follows is already too late.
        return self._finished

    async def wait_until_created(self) -> Task:
        # Shielded: a caller that gives up must not take the execution with it.
        return await asyncio.shield(self._created)

    # Ends the task with `outcome` unless its capability has already finished, in which
    # case its result stands. The first stop wins.
    def stop(self, outcome: TaskOutcome) -> None:
        if self._stop_outcome is None:
            self._stop_outcome = outcome
            self._stop_requested.set()

    async def run(self) -> None:
        try:
            task = await self._tasks_service._create_task(
                agent_id=self.agent.agent_id,
                command=self.capability_name,
                arguments=self._arguments,
                task_id=self.task_id,
            )
        except Exception as exc:
            await self._close_queues(discard_outbox=True)
            self._created.set_exception(exc)
            # The submitter may be gone. Reading the exception marks it as handled.
            self._created.exception()
            return
        # Announced here rather than by the submitter, which may be gone. In the
        # background, so that a slow handler does not hold up the task.
        run_async_background_task(
            coroutine=self._events_service.trigger_event(
                event_type=EventType.AGENT_TASKED,
                message=f"Tasked agent: {self.agent}",
                data={
                    "agent_id": str(self.agent.agent_id),
                    "task": task.to_json(),
                },
            )
        )
        self._created.set_result(task)

        task_logger = logger.bind(
            logger_name=f"Agent Task - {task}",
            logger_type=LoggerType.AGENT_TASK_LOGGER,
        )
        outcome = await self._run_capability(task=task, task_logger=task_logger)
        # What the capability left on its outbox is still delivered, unless the task
        # failed before its agent picked it up: the agent would then run a command that
        # the operator has already been told did not work.
        await self._close_queues(
            discard_outbox=outcome.state != TaskState.SUCCEEDED
            and not self.outbox.launch_delivered
        )
        completion = await self._save_outcome(outcome=outcome)
        self._finished = True
        if completion is None:
            self.agent.logger.error(
                "The outcome of task {} was dropped: its record no longer exists or was "
                "already finished.",
                task,
            )
            return

        # Everything below is derived from the saved completion, not the `outcome` passed
        # to `_save_outcome`: when the original outcome could not be persisted (for
        # example non-serializable result data), a fallback error outcome was saved
        # instead, and the system log must match the durable record rather than the
        # outcome that was dropped.
        if (
            completion.previous_state == TaskState.QUEUED
            and completion.task.state == TaskState.SUCCEEDED
        ):
            self.agent.logger.warning(
                "Agent {} completed task {} but the task never left QUEUED, its launch "
                "message was never popped so it was never acknowledged by the agent nor "
                "transitioned through RUNNING.",
                self.agent,
                completion.task,
            )
        if completion.entry is not None and completion.entry.message is not None:
            task_logger.log(
                EventLogger._LOGURU_LEVELS[completion.entry.event_type],
                completion.entry.message,
            )
        await self._events_service.trigger_event(
            event_type=EventType.AGENT_TASK_COMPLETED,
            message=(
                f"Agent {self.agent} completed task {completion.task} with status "
                f"{completion.task.status_text}"
            ),
            data={
                "agent_id": str(self.agent.agent_id),
                "task": await self._serialize_completed_task(task=completion.task),
            },
        )

    async def _run_capability(self, task: Task, task_logger) -> TaskOutcome:
        if self._stop_outcome is not None:
            return self._stop_outcome

        # Capabilities run with the services of their agent's handler, narrowed to the
        # capability's own agent so `self.services` exposes its file manager. Imported
        # here: the server services import this module.
        from consortium.server.server_services import AgentCapabilityServices

        try:
            capability = construct_bound(
                cls=self._agent_capability,
                bind=lambda capability: {
                    "_services": AgentCapabilityServices.for_agent_capability(
                        services=self.agent.agent_handler.services, agent=self.agent
                    ),
                    "_task_logger": task_logger,
                    "_event_logger": self._tasks_service.create_event_logger_for_task(
                        task_id=task.task_id,
                        system_logger=task_logger,
                    ),
                    "_task_messages_inbox": self.inbox,
                    "_task_messages_outbox": self.outbox,
                },
                arguments={"agent": self.agent, "task": task},
            )
        except Exception as exc:
            return self._outcome_of_error(
                task=task,
                exc=AgentCapabilityFatalError(
                    agent_capability_name=self.capability_name,
                    phase=AgentCapabilityPhase.LAUNCH,
                    underlying_exception=exc,
                ),
            )

        # The capability gets an asyncio task of its own, so that stopping it never
        # interrupts this one, which still has to save the outcome.
        capability_run = asyncio.create_task(
            capability.execute(
                task_launch_message=TaskLaunchMessageModel(
                    task_id=task.task_id,
                    command=task.command,
                    arguments=task.arguments,
                )
            )
        )
        stop_requested = asyncio.create_task(self._stop_requested.wait())
        try:
            await asyncio.wait(
                {capability_run, stop_requested},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not capability_run.done():
                capability_run.cancel()
                # Closed before waiting for the capability, so that the agent cannot
                # collect anything from a task that is being stopped.
                await self._close_queues(discard_outbox=True)
                await asyncio.wait({capability_run}, timeout=_STOP_GRACE_PERIOD)
                self._report_ignored_cancellation(
                    task=task, capability_run=capability_run
                )
                # A capability still running here ignored its cancellation and may raise
                # long after its task has ended. That error is ignored, but it is still
                # retrieved and redacted so it never surfaces as an unretrieved-task
                # exception carrying its chain.
                if not capability_run.done():
                    capability_run.add_done_callback(self._log_abandoned_capability)
                return self._stop_outcome
        finally:
            stop_requested.cancel()
            capability_run.cancel()

        if capability_run.cancelled():
            return self._outcome_of_error(
                task=task,
                exc=AgentCapabilityFatalError(
                    agent_capability_name=self.capability_name,
                    phase=AgentCapabilityPhase.EXECUTION,
                    underlying_exception=RuntimeError(
                        "The capability was cancelled by its own code."
                    ),
                ),
            )
        exc = capability_run.exception()
        if exc is not None:
            return self._outcome_of_error(task=task, exc=exc)

        result = capability_run.result()
        if result is not None and not isinstance(result, (Success, Failure)):
            self.agent.logger.warning(
                "Agent {} had a task {} that completed but returned a value that was "
                "`{!r}` instead of `Success`, `Failure` or `None`. The return value was "
                "ignored and the task was completed normally, but this should be fixed.",
                self.agent,
                task,
                result,
            )
        return outcome_of_result(capability_name=self.capability_name, result=result)

    # The outbox goes first: it is then discarded before anything is awaited, so that no
    # reader can collect the launch message after the caller decided to discard it.
    async def _close_queues(self, discard_outbox: bool) -> None:
        await self.outbox.shutdown(immediate=discard_outbox)
        await self.inbox.shutdown(immediate=True)

    # A capability that does not let its cancellation propagate is an extension bug. The
    # task ends all the same, but quietly recovering would leave it undiagnosable.
    def _report_ignored_cancellation(
        self, task: Task, capability_run: asyncio.Task
    ) -> None:
        if not capability_run.done():
            self.agent.logger.warning(
                "Agent {} had capability '{}' still running {} seconds after task {} was "
                "stopped. The task ended without it. Capabilities must let "
                "CancelledError propagate.",
                self.agent,
                self.capability_name,
                _STOP_GRACE_PERIOD,
                task.task_id,
            )
        elif not capability_run.cancelled() and capability_run.exception() is None:
            self.agent.logger.warning(
                "Agent {} had capability '{}' suppress the cancellation of task {} and "
                "return normally. Its result was ignored. Capabilities must let "
                "CancelledError propagate rather than catching it and returning.",
                self.agent,
                self.capability_name,
                task.task_id,
            )

    def _log_abandoned_capability(self, capability_run: asyncio.Task) -> None:
        if capability_run.cancelled():
            return
        exc = capability_run.exception()
        if exc is None:
            return
        self.agent.logger.opt(
            exception=None if contains_database_error(exc) else exc
        ).error(
            "Agent {} had capability '{}' raise after task {} was stopped. The error "
            "was ignored. {}: {}",
            self.agent,
            self.capability_name,
            self.task_id,
            type(exc).__name__,
            exc,
        )

    def _outcome_of_error(self, task: Task, exc: Exception) -> TaskOutcome:
        if isinstance(exc, AgentCapabilityFatalError):
            self.agent.logger.error(
                "Agent {} had capability '{}' fail fatally on task {}. {}",
                self.agent,
                self.capability_name,
                task.task_id,
                exc,
            )
        elif not isinstance(
            exc,
            (AgentCapabilityLaunchSignalError, AgentCapabilityExecutionSignalError),
        ):
            # Anything else escaped execute(), which classifies everything within the
            # capability contract, so it is a defect. The traceback is left out when a
            # database error is involved: it can carry the parameters bound to the query.
            self.agent.logger.opt(
                exception=None if contains_database_error(exc) else exc
            ).critical(
                "An unexpected exception escaped agent {} capability '{}' on task {}. "
                "{}: {}",
                self.agent,
                self.capability_name,
                task.task_id,
                type(exc).__name__,
                exc,
            )
        return outcome_of_error(capability_name=self.capability_name, exc=exc)

    # Keeps trying until the outcome is saved. None means there was no unfinished record to
    # save it to.
    async def _save_outcome(self, outcome: TaskOutcome) -> TaskCompletionResult | None:
        candidates = [outcome]
        for attempt, delay in enumerate(
            itertools.chain(
                _SAVE_RETRY_DELAYS, itertools.repeat(_SAVE_FALLBACK_RETRY_DELAY)
            ),
            start=1,
        ):
            for candidate in candidates:
                try:
                    return await self._tasks_service._complete_task(
                        task_id=self.task_id,
                        state=candidate.state,
                        error=candidate.error,
                        event_type=candidate.event_type,
                        entry_message=candidate.message,
                        entry_data=candidate.data,
                    )
                except Exception as exc:
                    error = exc
            self.agent.logger.error(
                "Failed to save the outcome of task {}, retrying in {}s. {}: {}",
                self.task_id,
                delay,
                type(error).__name__,
                error,
            )
            # The outcome may itself be what cannot be saved, for example data that is not
            # valid JSON. From here on a plain error is offered whenever it is refused.
            if len(candidates) == 1 and (
                attempt >= len(_SAVE_RETRY_DELAYS)
                or not isinstance(error, TasksDatabaseError)
            ):
                candidates.append(
                    outcome_of_error(capability_name=self.capability_name, exc=error)
                )
            await asyncio.sleep(delay)

    async def _serialize_completed_task(self, task: Task) -> dict[str, JsonValue]:
        if task.total_count <= 0:
            return task.to_json()
        try:
            page = await self._tasks_service.read_event_log_page(task_id=task.task_id)
        except TaskNotFoundError, TasksDatabaseError:
            # The task may be deleted as soon as it is finished. The completion is still
            # announced, without its log.
            return task.to_json()
        return task.to_json(event_log_page=page)
