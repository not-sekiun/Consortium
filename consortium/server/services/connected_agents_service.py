import uuid
from collections.abc import AsyncGenerator
from typing import TYPE_CHECKING, Any

from loguru import logger

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import (
    Payload,
    RegistrationMessageModel,
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.framework.services.connected_agents_service import (
    ConnectedAgentsServiceProtocol,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)

if TYPE_CHECKING:
    from consortium.framework.listeners.base_listener import BaseListener
    from consortium.server.objects.agent_objects import Agent
    from consortium.server.services.agents_service import AgentsService


class ConnectedAgentsService(ConnectedAgentsServiceProtocol):
    def __init__(
        self,
        listener: BaseListener,
        agents_service: AgentsService,
    ) -> None:
        # Holds the listener, not its id: the service is built before the listener's
        # `__init__` creates `listener_id`.
        self._listener = listener
        self._agents_service = agents_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "Connected Agents Service"

    def __repr__(self) -> str:
        return "ConnectedAgentsService()"

    def _validate_agent_connected_to_listener(self, agent_id: str | uuid.UUID) -> Agent:
        agent = self._agents_service.get_agent_by_agent_id(agent_id=agent_id)
        connected_listener = agent.connected_listener
        if (
            connected_listener is None
            or connected_listener.listener_id != self._listener.listener_id
        ):
            raise AgentNotFoundError(agent_id=agent.agent_id)
        return agent

    @log_and_propagate_error_on_service_method
    def register_agent(
        self,
        registration_message: RegistrationMessageModel | None = None,
        payload_id: str | uuid.UUID | None = None,
        agent_type: str | None = None,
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
    ) -> Agent:
        return self._agents_service.register_agent(
            listener_id=self._listener.listener_id,
            registration_message=registration_message,
            payload_id=payload_id,
            agent_type=agent_type,
            name=name,
            description=description,
            endpoint=endpoint,
            user=user,
            is_admin=is_admin,
            os=os,
            version=version,
            arch=arch,
            pid=pid,
            locale=locale,
            remote_ip=remote_ip,
            local_ip=local_ip,
            hostname=hostname,
            agent_data=agent_data,
        )

    @log_and_propagate_error_on_service_method
    async def deregister_agent_by_agent_id(self, agent_id: str | uuid.UUID) -> None:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        await self._agents_service.deregister_agent_by_agent_id(agent_id=agent_id)

    @log_and_propagate_error_on_service_method
    def check_in_agent_by_agent_id(self, agent_id: str | uuid.UUID) -> None:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        self._agents_service.check_in_agent_by_agent_id(agent_id=agent_id)

    @log_and_propagate_error_on_service_method
    async def get_next_task_message_by_task_id(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None | END_OF_STREAM:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        self._agents_service.check_in_agent_by_agent_id(agent_id=agent_id)
        return await self._agents_service.get_next_task_message_by_task_id(
            agent_id=agent_id,
            task_id=task_id,
            timeout=timeout,
        )

    @log_and_propagate_error_on_service_method
    async def get_next_task_message_sequential(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        self._agents_service.check_in_agent_by_agent_id(agent_id=agent_id)
        return await self._agents_service.get_next_task_message_sequential(
            agent_id=agent_id,
            timeout=timeout,
        )

    @log_and_propagate_error_on_service_method
    async def get_next_task_message_any(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        self._agents_service.check_in_agent_by_agent_id(agent_id=agent_id)
        return await self._agents_service.get_next_task_message_any(
            agent_id=agent_id,
            timeout=timeout,
        )

    async def drain_task_messages_by_task_id(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        async for task_message in self._agents_service.drain_task_messages_by_task_id(
            agent_id=agent_id,
            task_id=task_id,
        ):
            yield task_message

    async def drain_task_messages_sequential(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        async for task_message in self._agents_service.drain_task_messages_sequential(
            agent_id=agent_id,
        ):
            yield task_message

    async def drain_task_messages_any(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        self._validate_agent_connected_to_listener(agent_id=agent_id)
        async for task_message in self._agents_service.drain_task_messages_any(
            agent_id=agent_id,
        ):
            yield task_message

    @log_and_propagate_error_on_service_method
    async def dispatch_task_output_message(
        self,
        agent_id: str | uuid.UUID,
        task_output_message: TaskOutputMessageModel | None = None,
        task_id: str | uuid.UUID | None = None,
        success: bool | None = None,
        message: str = "",
        data: dict[str, Any] | None = None,
        payload: Payload | bytes | bytearray | None = None,
    ) -> bool:
        if task_output_message is None:
            if task_id is None or success is None:
                raise ValueError(
                    "dispatch_task_output_message requires either a "
                    "'task_output_message', or both a 'task_id' and a 'success'."
                )
            task_output_message = TaskOutputMessageModel.from_json(
                message_json={
                    "task_id": str(task_id),
                    "success": success,
                    "message": message,
                    "data": data if data is not None else {},
                },
                payload=payload,
            )

        self._validate_agent_connected_to_listener(agent_id=agent_id)
        self._agents_service.check_in_agent_by_agent_id(agent_id=agent_id)
        return await self._agents_service.dispatch_task_output_message(
            agent_id=agent_id,
            task_output_message=task_output_message,
        )

    @log_and_propagate_error_on_service_method
    def get_all_agents(self) -> list[Agent]:
        all_agents = self._agents_service.get_all_agents()
        connected_agents = []
        for agent in all_agents:
            connected_listener = agent.connected_listener
            if (
                connected_listener is not None
                and connected_listener.listener_id == self._listener.listener_id
            ):
                connected_agents.append(agent)
        return connected_agents

    @log_and_propagate_error_on_service_method
    def get_agent_by_agent_id(self, agent_id: str | uuid.UUID) -> Agent:
        return self._validate_agent_connected_to_listener(agent_id=agent_id)
