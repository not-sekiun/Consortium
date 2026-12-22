import copy
import uuid
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import AgentStatus, TaskState
from consortium.framework._core.runnables import (
    State,
)
from consortium.framework._core.utils import (
    generate_random_human_readable_name,
    utc_now,
)
from consortium.framework.listeners import BaseListener
from consortium.server.exceptions.object_exceptions.agent_object_exceptions import (
    AgentTaskNotFoundError,
)
from consortium.server.exceptions.service_exceptions.listeners_service_exceptions import (
    ListenerNotFoundError,
)
from consortium.server.exceptions.service_exceptions.tasks_service_exceptions import (
    TaskNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.task_objects import Task
from consortium.server.utils.uuid_utils import normalize_uuid

if TYPE_CHECKING:
    from consortium.framework.agents.base_agent_handler import BaseAgentHandler
    from consortium.server.services.listeners_service import ListenersService
    from consortium.server.services.tasks_service import TasksService


class Agent:
    def __init__(
        self,
        tasks_service: TasksService,
        listeners_service: ListenersService,
        listener_id: str | uuid.UUID,
        agent_handler: BaseAgentHandler,
        payload_id: str | None = None,
        name: str | None = None,
        description: str = "",
        endpoint: str = "",
        user: str | None = None,
        is_admin: bool | None = None,
        os: str | None = None,
        version: str | None = None,
        arch: str | None = None,
        pid: int | None = None,
        locale: str | None = None,
        remote_ip: str | None = None,
        local_ip: str | None = None,
        hostname: str | None = None,
        agent_data: dict[str, Any] | None = None,
    ):
        # Store the listener ID privately we reference the listener via a property to
        # always get the latest state of the listener.
        self._listener_id = listener_id

        self.agent_id = uuid.uuid4()

        # The handler is kept for the life of the agent, so the agent can still be tasked
        # if its handler is unloaded.
        self.agent_handler = agent_handler
        self.agent_type = agent_handler.agent_type
        self.payload_id = payload_id
        self.name = generate_random_human_readable_name() if name is None else name
        self.description = description
        self.endpoint = endpoint
        self.user = user
        self.is_admin = is_admin
        self.os = os
        self.version = version
        self.arch = arch
        self.pid = pid
        self.locale = locale
        self.remote_ip = remote_ip
        self.local_ip = local_ip
        self.hostname = hostname
        self.agent_data = {} if agent_data is None else agent_data

        self.logger = logger.bind(
            logger_name=f"Agent {self}",
            logger_type=LoggerType.AGENT_LOGGER,
        )
        self.datetime_first_checked_in = utc_now()
        self.datetime_last_checked_in = utc_now()

        self._tasks_service = tasks_service
        self._listeners_service = listeners_service
        # By default, agents are considered ACTIVE when created. `self._status` is used
        # to track the reported status of the agent while the framework may
        # automatically infer other statuses such as ORPHANED or UNREACHABLE based on
        # the state of the attached listener. Even if an agent was marked as ACTIVE or
        # INACTIVE by the listener, the moment it is not running or deleted, the agent
        # state will be ORPHANED or UNREACHABLE respectively.
        self._status = AgentStatus.ACTIVE

    def __repr__(self) -> str:
        return (
            f"Agent("
            f"agent_type={self.agent_type!r}, "
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"endpoint={self.endpoint!r}, "
            f"user={self.user!r}, "
            f"is_admin={self.is_admin!r}, "
            f"os={self.os!r}, "
            f"version={self.version!r}, "
            f"arch={self.arch!r}, "
            f"pid={self.pid!r}, "
            f"locale={self.locale!r}, "
            f"remote_ip={self.remote_ip!r}, "
            f"local_ip={self.local_ip!r}, "
            f"agent_data={self.agent_data!r}"
            f")"
        )

    def __str__(self) -> str:
        return f"'{self.name}' ({self.agent_id})"

    @property
    def connected_listener(self) -> BaseListener | None:
        if self._listener_id is None:
            return None

        try:
            return self._listeners_service.get_listener_by_listener_id(
                listener_id=self._listener_id
            )
        except ListenerNotFoundError:
            # Listener was deleted, clear the reference to prevent repeated querying
            # of the non-existent listener.
            self._listener_id = None
            return None

    @property
    def status(self) -> AgentStatus:
        if self._listener_id is None:
            return AgentStatus.UNREACHABLE
        try:
            listener = self._listeners_service.get_listener_by_listener_id(
                listener_id=self._listener_id
            )
        except ListenerNotFoundError:
            # Listener was deleted, clear the reference to prevent repeated querying
            # of the non-existent listener.
            self._listener_id = None
            return AgentStatus.UNREACHABLE

        if listener.status.state != State.RUNNING:
            # When the listener is not running we consider the agent to be ORPHANED.
            # When the listener comes back online the agent is considered INACTIVE until
            # the listener explicitly marks it as ACTIVE again OR the agent checks in
            # again at which point the `agents_service.check_in_agent_by_agent_id`
            # method will mark the agent as ACTIVE again.
            self._status = AgentStatus.INACTIVE
            return AgentStatus.ORPHANED

        return self._status

    async def get_all_tasks(
        self,
        state: TaskState | None = None,
    ) -> list[Task]:
        return await self._tasks_service.get_all_tasks(
            agent_id=self.agent_id,
            status=state,
        )

    async def get_all_queued_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.QUEUED)

    async def get_all_running_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.RUNNING)

    async def get_all_succeeded_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.SUCCEEDED)

    async def get_all_failed_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.FAILED)

    async def get_all_errored_tasks(self) -> list[Task]:
        return await self.get_all_tasks(state=TaskState.ERRORED)

    async def get_task_by_task_id(
        self,
        task_id: str | uuid.UUID,
        state: TaskState | None = None,
    ) -> Task:
        task = await self._tasks_service.find_task(
            task_id=task_id,
            agent_id=self.agent_id,
            status=state,
        )
        if task is None:
            raise AgentTaskNotFoundError(task_id=normalize_uuid(value=task_id))
        return task

    async def get_queued_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.QUEUED)

    async def get_running_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.RUNNING)

    async def get_succeeded_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(
            task_id=task_id, state=TaskState.SUCCEEDED
        )

    async def get_failed_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.FAILED)

    async def get_errored_task_by_task_id(self, task_id: str | uuid.UUID) -> Task:
        return await self.get_task_by_task_id(task_id=task_id, state=TaskState.ERRORED)

    async def delete_task_by_task_id(self, task_id: str | uuid.UUID) -> None:
        if (
            await self._tasks_service.find_task(
                task_id=task_id,
                agent_id=self.agent_id,
            )
            is None
        ):
            raise AgentTaskNotFoundError(task_id=str(task_id))
        try:
            # Only a vanished record is translated. TaskNotDeletableError propagates as
            # itself: the task provably belongs to this agent, having just resolved
            # through the agent scoped lookup above, so reporting it as not found would
            # describe a running task as a missing one.
            await self._tasks_service.delete_task_by_task_id(task_id=task_id)
        except TaskNotFoundError:
            raise AgentTaskNotFoundError(task_id=str(task_id)) from None

    def mark_as_active(self) -> None:
        self._status = AgentStatus.ACTIVE

    def mark_as_inactive(self) -> None:
        self._status = AgentStatus.INACTIVE

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "agent_id": str(self.agent_id),
            "name": self.name,
            "description": self.description,
            "endpoint": self.endpoint,
            "agent_type": self.agent_type,
            "capabilities": {
                name: capability.to_json()
                for name, capability in self.agent_handler.capabilities.items()
            },
            "user": self.user,
            "is_admin": self.is_admin,
            "os": self.os,
            "version": self.version,
            "arch": self.arch,
            "pid": self.pid,
            "locale": self.locale,
            "remote_ip": self.remote_ip,
            "local_ip": self.local_ip,
            "hostname": self.hostname,
            "datetime_first_checked_in": self.datetime_first_checked_in.isoformat(),
            "datetime_last_checked_in": self.datetime_last_checked_in.isoformat(),
            "status": self.status,
            "connected_listener": self.connected_listener.to_json_reference()
            if self.connected_listener is not None
            else None,
            "agent_data": copy.deepcopy(self.agent_data),
        }

    def to_json_reference(self) -> dict[str, JsonValue]:
        return {
            "agent_id": str(self.agent_id),
            "name": self.name,
            "agent_type": self.agent_type,
        }
