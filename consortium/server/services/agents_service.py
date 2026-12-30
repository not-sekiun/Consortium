import asyncio
import uuid
from collections.abc import AsyncGenerator, Collection
from typing import Any, get_type_hints

from loguru import logger
from pydantic import UUID4, BaseModel, JsonValue, ValidationError, field_validator
from pydantic_core import to_json

from consortium.api.models.agent_models import AgentSort
from consortium.api.models.enums import AgentStatus, EventType
from consortium.framework._core.extensions import construct_bound
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import utc_now
from consortium.framework.agents._task_messages_queue import END_OF_STREAM
from consortium.framework.agents.agent_message_models import (
    Payload,
    RegistrationMessageModel,
    TaskInputMessageModel,
    TaskLaunchMessageModel,
    TaskOutputMessageModel,
)
from consortium.framework.agents.base_agent_handler import BaseAgentHandler
from consortium.framework.agents.base_agent_hook import (
    AgentLifecycleEvent,
    BaseAgentHook,
)
from consortium.framework.object_exceptions.agent_object_exceptions import (
    AgentCreationParameterTypeError,
    AgentRegistrationDeniedError,
    AgentTypeResolutionError,
)
from consortium.framework.objects.task_objects import Task
from consortium.framework.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
)
from consortium.framework.service_exceptions.agents_service_exceptions import (
    AgentNotFoundError,
)
from consortium.framework.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.framework.services.agents_service import (
    AgentsServiceProtocol,
)
from consortium.framework.signal_exceptions.agent_hooks_signal_exceptions import (
    AgentRegistrationDeniedError as AgentRegistrationDeniedSignalError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.objects.agent_objects import Agent
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.events_service import EventsService
from consortium.server.services.listeners_service import ListenersService
from consortium.server.services.payloads_service import PayloadsService
from consortium.server.services.task_execution_service import TaskExecutionService
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_async_background_task,
    run_with_time_limit,
)
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import normalize_uuid, parse_uuid


class _AgentParametersModel(BaseModel):
    listener_id: UUID4
    payload_id: UUID4 | None
    agent_type: str | None
    name: str | None
    description: str
    endpoint: str
    user: str | None
    is_admin: bool | None
    os: str | None
    version: str | None
    arch: str | None
    pid: int | None
    locale: str | None
    remote_ip: str | None
    local_ip: str | None
    hostname: str | None
    agent_data: dict[str, JsonValue]
    supported_capabilities: list[str] | None

    # Half of a surrogate pair passes for a string, but an agent with one could not be sent
    # to any client.
    @field_validator("*")
    @classmethod
    def _require_encodable(cls, value: Any) -> Any:
        to_json(value)
        return value


def _instantiate_agent_hook(
    hook_cls: type[BaseAgentHook],
    agent: Agent,
    hook_logger: Any,
) -> BaseAgentHook:
    return construct_bound(
        cls=hook_cls,
        bind=lambda _hook: {
            "_services": agent.agent_handler._services,
            "_hook_logger": hook_logger,
        },
        arguments={"agent": agent},
    )


class AgentsService(AgentsServiceProtocol):
    def __init__(
        self,
        events_service: EventsService,
        task_execution_service: TaskExecutionService,
        listeners_service: ListenersService,
        payloads_service: PayloadsService,
        agent_handlers_service: AgentHandlersService,
        extension_timeouts: ExtensionTimeoutsConfigModel,
    ) -> None:
        self._events_service = events_service
        self._task_execution_service = task_execution_service
        self._listeners_service = listeners_service
        self._payloads_service = payloads_service
        self._agent_handlers_service = agent_handlers_service
        self._extension_timeouts = extension_timeouts
        self._agents: dict[str, Agent] = {}
        # The latest ON_CHECKED_IN hook run of each agent, cancelled on removal.
        self._check_in_hook_tasks: dict[str, asyncio.Task] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return "Agents Service"

    def __repr__(self) -> str:
        return "AgentsService()"

    # An agent cannot be tasked without the handler of its agent type, so one that does not
    # identify its type is not allowed to exist.
    def _resolve_agent_handler(
        self,
        payload_id: str | uuid.UUID | None,
        agent_type: str | None,
    ) -> BaseAgentHandler:
        if payload_id is None and agent_type is None:
            raise AgentTypeResolutionError._due_to_no_identifier_provided()
        if payload_id is not None:
            payload_id = normalize_uuid(value=payload_id)
            try:
                payload = self._payloads_service.get(resource_id=payload_id)
            except ResourceNotFoundError:
                raise AgentTypeResolutionError._due_to_payload_not_found_error(
                    payload_id=payload_id,
                ) from None
            # An agent type given alongside the payload takes precedence over it.
            if agent_type is None:
                agent_type = payload.agent_type
        try:
            return self._agent_handlers_service.get_by_agent_type(
                agent_type=agent_type,
            )
        except AgentHandlerNotFoundError:
            raise AgentTypeResolutionError._due_to_agent_type_not_found_error(
                agent_type_name=agent_type,
            ) from None

    def _cancel_check_in_hooks(self, agent_id: uuid.UUID) -> None:
        task = self._check_in_hook_tasks.pop(str(agent_id), None)
        if task is not None:
            task.cancel()

    async def _finish_removal(
        self,
        agent: Agent,
        error_message: str,
        lifecycle_event: AgentLifecycleEvent,
        event_type: EventType,
        event_message: str,
    ) -> None:
        await self._task_execution_service.stop_for_removed_agent(
            agent_id=agent.agent_id,
            error_message=error_message,
        )
        await self._run_agent_hooks(agent=agent, event=lifecycle_event)

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=event_type,
                message=event_message,
                data=agent.to_json(),
            )
        )
        self._logger.info("{}", event_message)
        self._logger.debug("- {!r}", agent)

    async def _run_agent_hooks(
        self,
        agent: Agent,
        event: AgentLifecycleEvent,
    ) -> None:
        agent_key = str(agent.agent_id)
        assert agent.agent_handler.hooks is not None
        for hook_cls in agent.agent_handler.hooks:
            if event not in hook_cls.execution_triggers:
                continue
            if (
                event is AgentLifecycleEvent.ON_REGISTERED
                and agent_key not in self._agents
            ):
                return
            hook_logger = logger.bind(
                logger_name=f"Agent Hook '{hook_cls.name}' - {agent}",
                logger_type=LoggerType.AGENT_LOGGER,
            )
            try:
                hook = _instantiate_agent_hook(
                    hook_cls=hook_cls,
                    agent=agent,
                    hook_logger=hook_logger,
                )
                await run_with_time_limit(
                    coroutine=hook.on_execute(event=event),
                    timeout=self._extension_timeouts.agent_hook,
                )
            except AgentRegistrationDeniedSignalError as exc:
                if event is AgentLifecycleEvent.ON_REGISTERED:
                    raise AgentRegistrationDeniedError(
                        agent_type=agent.agent_type,
                        hook_name=hook_cls.name,
                        reason=exc.message,
                        detail=exc.detail or None,
                    ) from None
                agent.logger.opt(exception=exc).error(
                    "Agent hook '{}' raised AgentRegistrationDeniedError during {} "
                    "(only valid during ON_REGISTERED). Ignored.",
                    hook_cls.name,
                    event,
                )
            except TaskInterruptedError as exc:
                agent.logger.error(
                    "Agent hook '{}' was interrupted during {} on agent {}: {}",
                    hook_cls.name,
                    event,
                    agent,
                    exc.message,
                )
            except Exception as exc:
                agent.logger.opt(exception=exc).error(
                    "Agent hook '{}' failed during {} on agent {}: {}: {}",
                    hook_cls.name,
                    event,
                    agent,
                    type(exc).__name__,
                    exc,
                )

    @log_and_propagate_error_on_service_method
    async def register(
        self,
        listener_id: str | uuid.UUID,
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
        supported_capabilities: list[str] | None = None,
    ) -> Agent:
        # A whole message wins over the individual fields rather than merging with them:
        # the two describe the same agent, and a merge would silently mix a validated
        # report with values the caller supplied separately.
        if registration_message is not None:
            payload_id = registration_message.payload_id
            agent_type = registration_message.agent_type
            endpoint = registration_message.endpoint
            user = registration_message.user
            is_admin = registration_message.is_admin
            os = registration_message.os
            version = registration_message.version
            arch = registration_message.arch
            pid = registration_message.pid
            locale = registration_message.locale
            remote_ip = registration_message.remote_ip
            local_ip = registration_message.local_ip
            hostname = registration_message.hostname
            agent_data = registration_message.agent_data
            supported_capabilities = registration_message.supported_capabilities

        if agent_data is None:
            agent_data = {}

        try:
            _AgentParametersModel(
                listener_id=listener_id,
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
                supported_capabilities=supported_capabilities,
            )
        except ValidationError as exc:
            raise AgentCreationParameterTypeError(
                parameter_name=str(exc.errors()[0]["loc"][0]),
                parameter_type=get_type_hints(_AgentParametersModel)[
                    exc.errors()[0]["loc"][0]
                ],
            ) from None

        # Check if the provided listener ID corresponds to an existing listener. This
        # will raise `ListenerNotFoundError` if it does not.
        self._listeners_service.get(listener_id=listener_id)
        agent_handler = self._resolve_agent_handler(
            payload_id=payload_id,
            agent_type=agent_type,
        )

        handler_capability_names = set(agent_handler.capabilities.keys())
        invalid_capabilities: list[str] = []
        if supported_capabilities is None:
            resolved_capabilities = frozenset(handler_capability_names)
        else:
            declared = set(supported_capabilities)
            resolved_capabilities = frozenset(declared & handler_capability_names)
            invalid_capabilities = sorted(declared - handler_capability_names)

        agent = Agent(
            listeners_service=self._listeners_service,
            listener_id=listener_id,
            agent_handler=agent_handler,
            payload_id=None if payload_id is None else normalize_uuid(value=payload_id),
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
            supported_capabilities=resolved_capabilities,
        )
        agent_key = str(agent.agent_id)
        self._agents[agent_key] = agent
        try:
            await self._run_agent_hooks(
                agent=agent,
                event=AgentLifecycleEvent.ON_REGISTERED,
            )
        except AgentRegistrationDeniedError, asyncio.CancelledError:
            self._agents.pop(agent_key, None)
            self._cancel_check_in_hooks(agent_id=agent.agent_id)
            await self._task_execution_service.stop_for_removed_agent(
                agent_id=agent.agent_id,
                error_message=(
                    "The owning agent's registration was cancelled or denied before "
                    "this task completed."
                ),
            )
            raise

        # If a hook or concurrent operator removed the agent while ON_REGISTERED hooks
        # were awaiting, refuse to announce or return a dead agent.
        if agent_key not in self._agents:
            raise AgentRegistrationDeniedError(
                agent_type=agent.agent_type,
                hook_name=None,
                reason="The agent was removed before its registration completed.",
            )

        if invalid_capabilities:
            self._logger.warning(
                "Agent {} (type '{}') declared unsupported capability/capabilities not "
                "defined by its handler; ignoring: {}",
                agent,
                agent.agent_type,
                ", ".join(invalid_capabilities),
            )

        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.AGENT_REGISTERED,
                message=f"Registered agent: {agent}",
                data=agent.to_json(),
            )
        )
        self._logger.info("Registered agent: {}", agent)
        self._logger.debug("- {!r}", agent)

        return agent

    @log_and_propagate_error_on_service_method
    async def deregister(self, agent_id: str | uuid.UUID) -> None:
        agent = self.get(agent_id=agent_id)
        del self._agents[str(agent.agent_id)]
        self._cancel_check_in_hooks(agent_id=agent.agent_id)

        # In a task of its own, because the caller can be a check-in hook or a capability
        # of this agent, which are cancelled along with it.
        await asyncio.shield(
            run_async_background_task(
                coroutine=self._finish_removal(
                    agent=agent,
                    error_message=(
                        "The owning agent deregistered before this task completed."
                    ),
                    lifecycle_event=AgentLifecycleEvent.ON_DEREGISTERED,
                    event_type=EventType.AGENT_DEREGISTERED,
                    event_message=f"Deregistered agent: {agent}",
                )
            )
        )

    @log_and_propagate_error_on_service_method
    async def delete(self, agent_id: str | uuid.UUID) -> None:
        agent = self.get(agent_id=agent_id)
        del self._agents[str(agent.agent_id)]
        self._cancel_check_in_hooks(agent_id=agent.agent_id)

        # In a task of its own for the same reason as in `deregister`.
        await asyncio.shield(
            run_async_background_task(
                coroutine=self._finish_removal(
                    agent=agent,
                    error_message=(
                        "The owning agent was deleted by an operator before this task "
                        "completed."
                    ),
                    lifecycle_event=AgentLifecycleEvent.ON_DELETED,
                    event_type=EventType.AGENT_DELETED,
                    event_message=f"Deleted agent: {agent}",
                )
            )
        )

    @log_and_propagate_error_on_service_method
    def check_in(self, agent_id: str | uuid.UUID) -> None:
        agent = self.get(agent_id=agent_id)
        agent.datetime_last_checked_in = utc_now()
        agent.mark_as_active()
        # Serialize after the update so subscribers see this check-in, not the
        # previous one.
        run_async_background_task(
            coroutine=self._events_service.trigger(
                event_type=EventType.AGENT_CHECKED_IN,
                message=f"Checked in agent: {agent}",
                data=agent.to_json(),
            )
        )
        agent_key = str(agent.agent_id)
        existing = self._check_in_hook_tasks.get(agent_key)
        if (existing is None or existing.done()) and any(
            AgentLifecycleEvent.ON_CHECKED_IN in hook_cls.execution_triggers
            for hook_cls in agent.agent_handler.hooks
        ):
            self._check_in_hook_tasks[agent_key] = run_async_background_task(
                coroutine=self._run_agent_hooks(
                    agent=agent,
                    event=AgentLifecycleEvent.ON_CHECKED_IN,
                )
            )
        self._logger.debug("Checked in agent {!r}", agent)

    @log_and_propagate_error_on_service_method
    async def get_next_task_message(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None | END_OF_STREAM:
        agent = self.get(agent_id=agent_id)
        return await self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).get_next_task_message(task_id=task_id, timeout=timeout)

    @log_and_propagate_error_on_service_method
    async def get_next_task_message_sequential(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        agent = self.get(agent_id=agent_id)
        task_message = await self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).get_next_task_message_sequential(timeout=timeout)
        if task_message is END_OF_STREAM:
            raise AgentNotFoundError(agent_id=str(agent.agent_id))
        return task_message

    @log_and_propagate_error_on_service_method
    async def get_next_task_message_any(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        agent = self.get(agent_id=agent_id)
        task_message = await self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).get_next_task_message_any(timeout=timeout)
        if task_message is END_OF_STREAM:
            raise AgentNotFoundError(agent_id=str(agent.agent_id))
        return task_message

    async def drain_task_messages(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        agent = self.get(agent_id=agent_id)
        async for task_message in self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).drain_task_messages(task_id=task_id):
            yield task_message

    async def drain_task_messages_sequential(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        agent = self.get(agent_id=agent_id)
        async for task_message in self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).drain_task_messages_sequential():
            yield task_message

    async def drain_task_messages_any(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        agent = self.get(agent_id=agent_id)
        async for task_message in self._task_execution_service.get_outboxes(
            agent_id=agent.agent_id
        ).drain_task_messages_any():
            yield task_message

    @log_and_propagate_error_on_service_method
    async def submit_task_message(
        self,
        agent_id: str | uuid.UUID,
        task_output_message: TaskOutputMessageModel | None = None,
        task_id: str | uuid.UUID | None = None,
        success: bool | None = None,
        message: str = "",
        data: dict[str, Any] | None = None,
        payload: Payload | bytes | bytearray | None = None,
    ) -> bool:
        # A whole message wins over the individual fields rather than merging with them:
        # the two describe the same result, and a merge would silently mix a validated
        # report with values the caller supplied separately.
        if task_output_message is None:
            if task_id is None or success is None:
                raise ValueError(
                    "submit_task_message requires either a "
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

        agent = self.get(agent_id=agent_id)
        delivered = await self._task_execution_service.submit_task_message(
            agent_id=agent.agent_id,
            task_output_message=task_output_message,
        )
        if delivered:
            self._logger.debug(
                "Submitted result for task ID {} to agent {!r}",
                task_output_message.task_id,
                agent,
            )
        return delivered

    @log_and_propagate_error_on_service_method
    def get(self, agent_id: str | uuid.UUID) -> Agent:
        agent_id = normalize_uuid(value=agent_id)

        try:
            agent = self._agents[agent_id]
        except KeyError:
            raise AgentNotFoundError(agent_id=agent_id) from None

        self._logger.debug("Retrieved agent: {!r}", agent)
        return agent

    @log_and_propagate_error_on_service_method
    def get_all(
        self,
        agent_type: str | None = None,
        status: AgentStatus | None = None,
        listener_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentSort = "datetime_first_checked_in",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Agent]:
        agents = list(self._agents.values())
        if agent_type is not None:
            agents = [agent for agent in agents if agent.agent_type == agent_type]
        if status is not None:
            agents = [agent for agent in agents if agent.status == status]
        if listener_id is not None:
            # A value that is not a UUID parses to None, which no listener has as its ID.
            parsed_listener_id = parse_uuid(value=listener_id)
            agents = [
                agent
                for agent in agents
                if (listener := agent.connected_listener) is not None
                and listener.listener_id == parsed_listener_id
            ]

        agents = filter_sort_and_page_items(
            items=agents,
            get_id=lambda agent: agent.agent_id,
            get_search_texts=lambda agent: (
                agent.name,
                agent.description,
                agent.hostname,
                agent.user,
                agent.remote_ip,
                agent.local_ip,
            ),
            sort_keys={
                "datetime_first_checked_in": lambda agent: (
                    agent.datetime_first_checked_in
                ),
                "datetime_last_checked_in": lambda agent: (
                    agent.datetime_last_checked_in
                ),
                "name": lambda agent: agent.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug("Retrieved agents ({} retrieved)", len(agents))
        return agents

    @log_and_propagate_error_on_service_method
    async def task(
        self,
        agent_id: str | uuid.UUID,
        command: str,
        arguments: dict[str, Any],
    ) -> Task:
        agent = self.get(agent_id=agent_id)

        task = await self._task_execution_service.submit(
            agent=agent, command=command, arguments=arguments
        )

        self._logger.info("Tasked agent {} with task {}", agent, task)
        self._logger.debug("Tasked agent {!r} with task {!r}", agent, task)
        return task

    @log_and_propagate_error_on_service_method
    async def cancel_task(self, task_id: str | uuid.UUID) -> None:
        await self._task_execution_service.cancel(task_id=task_id)

    @log_and_propagate_error_on_service_method
    def update(
        self,
        agent_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> Agent:
        agent = self.get(agent_id=agent_id)

        updated = {}

        if name is not None and name != agent.name:
            old_name = agent.name
            agent.name = name
            self._logger.info(
                "Updated agent {} name from '{}' to '{}'",
                agent,
                old_name,
                agent.name,
            )
            self._logger.debug("- {!r}", agent)
            updated["name"] = {
                "old": old_name,
                "new": agent.name,
            }

        if description is not None and description != agent.description:
            old_description = agent.description
            agent.description = description
            self._logger.debug(
                "Updated agent {} description from '{}' to '{}'",
                agent,
                old_description,
                agent.description,
            )
            self._logger.debug("- {!r}", agent)
            updated["description"] = {
                "old": old_description,
                "new": agent.description,
            }

        if updated:
            run_async_background_task(
                coroutine=self._events_service.trigger(
                    event_type=EventType.AGENT_UPDATED,
                    message=f"Updated agent: {agent}",
                    data={
                        "agent": agent.to_json(),
                        "updated": updated,
                    },
                )
            )
        else:
            self._logger.debug(
                "No updates applied to agent {} as no changes were detected even "
                "though the update method was called",
                agent,
            )

        return agent
