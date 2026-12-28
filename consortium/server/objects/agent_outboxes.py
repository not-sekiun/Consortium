import asyncio
import uuid
from collections.abc import AsyncGenerator, Callable
from typing import TYPE_CHECKING

from consortium.framework.agents._task_messages_queue import (
    END_OF_STREAM,
    TaskMessagesQueue,
)
from consortium.framework.agents.agent_message_models import (
    TaskInputMessageModel,
    TaskLaunchMessageModel,
)
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentTaskNotFoundError,
)
from consortium.server.utils.uuid_utils import normalize_uuid

if TYPE_CHECKING:
    from consortium.server.services.tasks_service import TasksService

type OutboxMessage = TaskLaunchMessageModel | TaskInputMessageModel


# The messages waiting to be collected by one agent: an outbox per task, in the order the
# tasks were submitted. Empty or discarded outboxes are removed eagerly when their
# execution finishes; an outbox with buffered messages left by a finished capability
# remains until drained, deleted, or the agent is removed.
class AgentOutboxes:
    def __init__(self, agent_id: uuid.UUID, tasks_service: TasksService) -> None:
        self._agent_id = agent_id
        self._tasks_service = tasks_service
        self._outboxes: dict[uuid.UUID, TaskMessagesQueue] = {}
        self._closed = False
        # The one signal every reader waits on. Each outbox notifies it when a message is
        # put or its stream ends, always after releasing its own lock, and a reader never
        # holds it while touching an outbox's lock, so the two are never held together.
        self.activity = asyncio.Condition()

    def add(self, task_id: uuid.UUID, outbox: TaskMessagesQueue) -> None:
        self._outboxes[task_id] = outbox

    def remove(self, task_id: uuid.UUID) -> None:
        self._outboxes.pop(task_id, None)

    # Drops every message and ends every read, for an agent that is gone.
    async def close(self) -> None:
        self._closed = True
        self._outboxes.clear()
        async with self.activity:
            self.activity.notify_all()

    def _select_by_task_id(
        self, task_id: uuid.UUID
    ) -> Callable[[], uuid.UUID | END_OF_STREAM | None]:
        def _select() -> uuid.UUID | END_OF_STREAM | None:
            outbox = self._outboxes.get(task_id)
            if outbox is None:
                return END_OF_STREAM
            if outbox.is_at_end_of_stream():
                del self._outboxes[task_id]
                return END_OF_STREAM
            return None if outbox.empty() else task_id

        return _select

    async def get_next_task_message_by_task_id(
        self,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> OutboxMessage | None | END_OF_STREAM:
        # Returns None when the timeout runs out (poll again) and END_OF_STREAM once the
        # task's messages have all been delivered (move on).
        task = await self._tasks_service.find_task(
            task_id=task_id, agent_id=self._agent_id
        )
        if task is None:
            raise AgentTaskNotFoundError(task_id=normalize_uuid(value=task_id))

        return await self._get_next_task_message(
            select=self._select_by_task_id(task_id=task.task_id),
            timeout=timeout,
        )

    async def get_next_task_message_sequential(
        self, timeout: float | None = None
    ) -> OutboxMessage | None | END_OF_STREAM:
        # Finishes the earliest task's messages before starting on the next task's. New
        # tasks can always arrive, so END_OF_STREAM only means that the agent is gone.
        def _select() -> uuid.UUID | None:
            self._drop_ended_outboxes()
            for task_id, outbox in self._outboxes.items():
                return None if outbox.empty() else task_id
            return None

        return await self._get_next_task_message(select=_select, timeout=timeout)

    async def get_next_task_message_any(
        self, timeout: float | None = None
    ) -> OutboxMessage | None | END_OF_STREAM:
        # Takes from the earliest task that has a message waiting. New tasks can always
        # arrive, so END_OF_STREAM only means that the agent is gone.
        def _select() -> uuid.UUID | None:
            self._drop_ended_outboxes()
            for task_id, outbox in self._outboxes.items():
                if not outbox.empty():
                    return task_id
            return None

        return await self._get_next_task_message(select=_select, timeout=timeout)

    async def drain_task_messages_by_task_id(
        self, task_id: str | uuid.UUID
    ) -> AsyncGenerator[OutboxMessage]:
        task = await self._tasks_service.find_task(
            task_id=task_id, agent_id=self._agent_id
        )
        if task is None:
            raise AgentTaskNotFoundError(task_id=normalize_uuid(value=task_id))

        select = self._select_by_task_id(task_id=task.task_id)
        while True:
            task_message = await self._get_next_task_message(
                select=select, timeout=None
            )
            if task_message is END_OF_STREAM:
                return
            yield task_message

    async def drain_task_messages_sequential(self) -> AsyncGenerator[OutboxMessage]:
        while True:
            task_message = await self.get_next_task_message_sequential()
            if task_message is END_OF_STREAM:
                return
            yield task_message

    async def drain_task_messages_any(self) -> AsyncGenerator[OutboxMessage]:
        while True:
            task_message = await self.get_next_task_message_any()
            if task_message is END_OF_STREAM:
                return
            yield task_message

    def _drop_ended_outboxes(self) -> None:
        for task_id, outbox in list(self._outboxes.items()):
            if outbox.is_at_end_of_stream():
                del self._outboxes[task_id]

    # `select` picks the outbox to read: a task ID, END_OF_STREAM to stop, or None to wait
    # for activity. It runs before the timeout is checked, so a timeout of 0 still polls.
    async def _get_next_task_message(
        self,
        select: Callable[[], uuid.UUID | END_OF_STREAM | None],
        timeout: float | None,
    ) -> OutboxMessage | None | END_OF_STREAM:
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        while True:
            async with self.activity:
                while not self._closed and (selected := select()) is None:
                    remaining = None if deadline is None else deadline - loop.time()
                    if remaining is not None and remaining <= 0:
                        return None
                    try:
                        await asyncio.wait_for(self.activity.wait(), remaining)
                    except TimeoutError:
                        return None
            if self._closed or selected is END_OF_STREAM:
                return END_OF_STREAM

            task_message = await self._take(task_id=selected)
            # None: another reader got there first, or the task was deleted. Look again.
            if task_message is not None:
                return task_message

    async def _take(self, task_id: uuid.UUID) -> OutboxMessage | None:
        outbox = self._outboxes.get(task_id)
        if outbox is None:
            return None

        # Runs while the message is still on the outbox, so a failed query leaves it there
        # for the agent's next poll instead of losing it.
        async def _confirm_delivery(task_message: OutboxMessage) -> None:
            # Collecting the launch message is the point at which the agent has picked up
            # the task.
            if isinstance(task_message, TaskLaunchMessageModel):
                if (
                    await self._tasks_service.mark_task_running(task_id=task_id)
                    is not None
                ):
                    return
                # Launch for a task that is no longer QUEUED (for example a fast
                # fire-and-forget capability that already succeeded): still deliver
                # unless the task was deleted.
                if await self._tasks_service.find_task(task_id=task_id) is None:
                    raise AgentTaskNotFoundError(task_id=str(task_id))
                return
            # Input messages on a live outbox need no SQL check: an unfinished task
            # cannot be deleted. Once the outbox is shut down the task may be terminal
            # and deleted, so verify it still exists before delivering trailing messages.
            if (
                outbox.is_shut_down
                and await self._tasks_service.find_task(task_id=task_id) is None
            ):
                raise AgentTaskNotFoundError(task_id=str(task_id))

        try:
            task_message = await outbox.get(
                timeout=0,
                before_dequeue=_confirm_delivery,
            )
        except AgentTaskNotFoundError:
            self._outboxes.pop(task_id, None)
            return None
        except TimeoutError:
            return None
        return None if task_message is END_OF_STREAM else task_message
