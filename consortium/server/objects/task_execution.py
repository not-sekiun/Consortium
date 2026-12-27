import asyncio
import itertools
import uuid
from typing import TYPE_CHECKING

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import EventType, TaskState
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.extensions import construct_bound
from consortium.framework.agents._resource_limits import (
    QUEUE_MAX_ITEMS,
    QUEUE_MEMORY_LIMIT,
)
from consortium.framework.agents._task_messages_queue import TaskMessagesQueue
from consortium.framework.agents.agent_message_models import TaskLaunchMessageModel
from consortium.framework.agents.agent_outcomes import Failure, Success
from consortium.framework.agents.base_agent_capability import AgentCapabilityPhase
from consortium.framework.channels import ChannelDirection
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilityFatalError,
)
from consortium.framework.signal_exceptions.agent_capabilties_signal_exception import (
    AgentCapabilityExecutionError as AgentCapabilityExecutionSignalError,
    AgentCapabilityLaunchError as AgentCapabilityLaunchSignalError,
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
    from consortium.server.services.channels_service import ChannelsService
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


# One task from submission to its saved outcome. `run` is the only thing that finishes the
# task, whatever ends it: the capability returning or failing, a stop, or a defect. That
# leaves nothing to race over, and a task is only ever unfinished while `run` is running.
# It is also the only thing that announces the task and that closes its queues and channels.
class TaskExecution:
    def __init__(
        self,
        agent: Agent,
        agent_capability: type[BaseAgentCapability],
        arguments: dict[str, JsonValue],
        outbox_activity: asyncio.Condition,
        events_service: EventsService,
        tasks_service: TasksService,
        channels_service: ChannelsService,
    ) -> None:
        self.task_id = uuid.uuid4()
        self.agent = agent
        self.capability_name = agent_capability.name
        # Each direction gets the same budget. It bounds one task, not the server.
        self.inbox = TaskMessagesQueue(
            maximum_memory_size=QUEUE_MEMORY_LIMIT,
            maximum_items=QUEUE_MAX_ITEMS,
        )
        self.outbox = TaskMessagesQueue(
            maximum_memory_size=QUEUE_MEMORY_LIMIT,
            maximum_items=QUEUE_MAX_ITEMS,
            queue_activity_notifier=outbox_activity,
        )
        self._agent_capability = agent_capability
        self._arguments = arguments
        self._events_service = events_service
        self._tasks_service = tasks_service
        self._channels_service = channels_service
        # One per spec the capability declares, by name. Opened here because the record
        # of the task, which `run` creates first, says which channels it has.
        self.channels = {
            name: channels_service.open(spec=spec, data={})
            for name, spec in agent_capability.channels.items()
        }
        self._created: asyncio.Future[Task] = asyncio.get_running_loop().create_future()
        self._stop_outcome: TaskOutcome | None = None
        self._stop_requested = asyncio.Event()
        self._abort_save = asyncio.Event()

    async def wait_until_created(self) -> Task:
        # Shielded: a caller that gives up must not take the execution with it.
        return await asyncio.shield(self._created)

    # Settles creation if this execution's coroutine was cancelled before its first step.
    def cancel_if_unstarted(self) -> bool:
        if self._created.done():
            return False
        self._created.cancel()
        return True

    # Ends the task with `outcome` unless its capability has already finished, in which
    # case its result stands. The first stop wins.
    def stop(self, outcome: TaskOutcome) -> None:
        if self._stop_outcome is None:
            self._stop_outcome = outcome
            self._stop_requested.set()

    # Wakes a save retry loop during shutdown so the execution exits before the database
    # is disposed.
    def abort_save(self) -> None:
        self._abort_save.set()

    async def run(self) -> None:
        try:
            task = await self._tasks_service._create_task(
                agent_id=self.agent.agent_id,
                command=self.capability_name,
                arguments=self._arguments,
                channels={
                    name: {
                        "channel_id": str(channel.channel_id),
                        "direction": str(channel.spec.direction),
                        "content_type": str(channel.spec.content_type),
                    }
                    for name, channel in self.channels.items()
                },
                task_id=self.task_id,
            )
        except asyncio.CancelledError:
            self.dispose_channels()
            try:
                await self.close_queues(discard_outbox=True)
            finally:
                if not self._created.done():
                    self._created.cancel()
            raise
        except Exception as exc:
            self.dispose_channels()
            await self.close_queues(discard_outbox=True)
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
        try:
            outcome = await self._run_capability(task=task, task_logger=task_logger)
            # What the capability left on its outbox is still delivered, unless the task
            # was stopped or failed before its agent picked it up: the agent would then
            # run a command that the operator has already been told did not work.
            discard_outbox = (
                self._stop_outcome is not None and outcome is self._stop_outcome
            ) or (
                outcome.state != TaskState.SUCCEEDED
                and not self.outbox.launch_delivered
            )
            await self.close_queues(discard_outbox=discard_outbox)
            # Before the outcome is saved, so that no client is left sending to a task
            # that has already ended.
            await self._finish_channels()
        except asyncio.CancelledError:
            self.dispose_channels()
            await self.close_queues(discard_outbox=True)
            raise

        completion = await self._save_outcome(outcome=outcome)
        if completion is None:
            if not self._abort_save.is_set():
                self.agent.logger.error(
                    "The outcome of task {} was dropped: its record no longer exists or "
                    "was already finished.",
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
        # Announced in the background so slow event hooks do not pin this execution or
        # stall shutdown. Server shutdown still drains pending background events before
        # tearing down extensions.
        run_async_background_task(
            coroutine=self._announce_completion(completion=completion)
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
                    "_channels": self.channels,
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
        abandoned = False
        try:
            await asyncio.wait(
                {capability_run, stop_requested},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not capability_run.done():
                abandoned = True
                capability_run.cancel()
                # Closed before waiting for the capability, so that the agent cannot
                # collect anything from a task that is being stopped.
                await self.close_queues(discard_outbox=True)
                await asyncio.wait({capability_run}, timeout=_STOP_GRACE_PERIOD)
                self._report_ignored_cancellation(
                    task=task, capability_run=capability_run
                )
                return self._stop_outcome
        except asyncio.CancelledError:
            abandoned = True
            raise
        finally:
            stop_requested.cancel()
            if abandoned:
                capability_run.cancel()
                # A stopped or abandoned capability can still raise: while cleaning up,
                # or long after its task has ended if it ignored its cancellation. That
                # error does not change the outcome, but it is retrieved, so that it is
                # logged here and not by asyncio as one that was never retrieved.
                capability_run.add_done_callback(self._log_abandoned_capability)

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
    async def close_queues(self, discard_outbox: bool) -> None:
        await self.outbox.shutdown(immediate=discard_outbox)
        await self.inbox.shutdown(immediate=True)

    # What the capability sent stays until it is read, but nothing reads what a client
    # sends any more.
    async def _finish_channels(self) -> None:
        for channel in self.channels.values():
            # The capability can reach the channels service, and dispose its own.
            if channel.is_disposed:
                continue
            if channel.spec.direction is ChannelDirection.INPUT:
                self._channels_service.dispose(channel_id=channel.channel_id)
                continue
            await channel.close()
            if channel.spec.direction is ChannelDirection.BIDIRECTIONAL:
                await channel._release_receiver()
            self._channels_service._dispose_if_finished(channel=channel)

    def dispose_channels(self) -> None:
        for channel in self.channels.values():
            if not channel.is_disposed:
                self._channels_service.dispose(channel_id=channel.channel_id)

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
        self.agent.logger.opt(exception=exc).error(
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
            # capability contract, so it is a defect.
            self.agent.logger.opt(exception=exc).critical(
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
    # save it to, or shutdown aborted the retry loop.
    async def _save_outcome(self, outcome: TaskOutcome) -> TaskCompletionResult | None:
        current_outcome = outcome
        used_fallback = False
        delays = itertools.chain(
            _SAVE_RETRY_DELAYS, itertools.repeat(_SAVE_FALLBACK_RETRY_DELAY)
        )

        while True:
            # Only clear `datetime_started` when an undelivered launch has been
            # irrevocably discarded. When the outbox stayed open for a fast-succeeding
            # capability, an agent can legitimately collect the launch while completion
            # is saving or retrying and its start timestamp must be preserved.
            clear_started = (
                self.outbox.is_discarded and not self.outbox.launch_delivered
            )
            try:
                return await self._tasks_service._complete_task(
                    task_id=self.task_id,
                    state=current_outcome.state,
                    error=current_outcome.error,
                    event_type=current_outcome.event_type,
                    entry_message=current_outcome.message,
                    entry_data=current_outcome.data,
                    clear_started=clear_started,
                )
            except TasksDatabaseError as exc:
                # Transient database failure: always keep retrying the real outcome,
                # never substitute a synthetic error while the database is recovering.
                if self._abort_save.is_set():
                    return None
                delay = next(delays)
                self.agent.logger.error(
                    "Failed to save the outcome of task {}, retrying in {}s. {}: {}",
                    self.task_id,
                    delay,
                    type(exc).__name__,
                    exc,
                )
                try:
                    await asyncio.wait_for(self._abort_save.wait(), timeout=delay)
                    return None
                except TimeoutError:
                    continue
            except Exception as exc:
                # Deterministic payload/serialization error (for example NaN in result
                # data or non-string message): switch immediately to a plain error
                # outcome without sleeping.
                if used_fallback:
                    self.agent.logger.opt(exception=exc).critical(
                        "Failed to save the fallback error outcome of task {}. {}: {}",
                        self.task_id,
                        type(exc).__name__,
                        exc,
                    )
                    return None
                self.agent.logger.error(
                    "Outcome of task {} could not be saved ({}: {}); recording error "
                    "outcome instead.",
                    self.task_id,
                    type(exc).__name__,
                    exc,
                )
                # The task is now ending as ERRORED rather than SUCCEEDED; discard an
                # uncollected launch so the agent never starts a task reported as errored.
                if not self.outbox.launch_delivered:
                    await self.outbox.shutdown(immediate=True)
                current_outcome = outcome_of_error(
                    capability_name=self.capability_name, exc=exc
                )
                used_fallback = True

    async def _announce_completion(self, completion: TaskCompletionResult) -> None:
        try:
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
        except Exception as exc:
            self.agent.logger.opt(exception=exc).critical(
                "Failed to announce the completion of task {}. {}: {}",
                self.task_id,
                type(exc).__name__,
                exc,
            )

    async def _serialize_completed_task(self, task: Task) -> dict[str, JsonValue]:
        if task.total_count <= 0:
            return task.to_json()
        try:
            page = await self._tasks_service.get_event_log_page(task_id=task.task_id)
        except TaskNotFoundError, TasksDatabaseError:
            # The task may be deleted as soon as it is finished. The completion is still
            # announced, without its log.
            return task.to_json()
        return task.to_json(event_log_page=page)
