import copy
import uuid
from typing import TYPE_CHECKING, Any

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import AgentStatus
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import (
    State,
)
from consortium.framework._core.utils import (
    generate_random_human_readable_name,
    utc_now,
)
from consortium.framework.listeners import BaseListener
from consortium.framework.objects.agent_objects import AgentProtocol
from consortium.framework.service_exceptions.listeners_service_exceptions import (
    ListenerNotFoundError,
)

if TYPE_CHECKING:
    from consortium.framework.agents.base_agent_handler import BaseAgentHandler
    from consortium.server.services.listeners_service import ListenersService


class Agent(AgentProtocol):
    def __init__(
        self,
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
        supported_capabilities: frozenset[str] | set[str] | list[str] | None = None,
    ):
        # Store the listener ID privately we reference the listener via a property to
        # always get the latest state of the listener.
        self._listener_id = listener_id

        self.agent_id = uuid.uuid4()

        # The handler is kept for the life of the agent, so the agent can still be tasked
        # if its handler is unloaded.
        self.agent_handler = agent_handler
        self.agent_type = agent_handler.agent_type
        if supported_capabilities is None:
            self.supported_capabilities = frozenset(agent_handler.capabilities.keys())
        else:
            self.supported_capabilities = frozenset(
                name
                for name in supported_capabilities
                if name in agent_handler.capabilities
            )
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

        self._listeners_service = listeners_service
        # Which run of its listener the agent was last marked as active in, or `None` if
        # it was marked as inactive since. It is active in that run only: after a restart
        # of the listener it is INACTIVE until it checks in or is marked as active again.
        # Agents are active when created.
        self._active_in_run: int | None = None
        self.mark_as_active()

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
            return self._listeners_service.get(listener_id=self._listener_id)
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
            listener = self._listeners_service.get(listener_id=self._listener_id)
        except ListenerNotFoundError:
            # Listener was deleted, clear the reference to prevent repeated querying
            # of the non-existent listener.
            self._listener_id = None
            return AgentStatus.UNREACHABLE

        if listener.status.state != State.RUNNING:
            return AgentStatus.ORPHANED

        if self._active_in_run == listener._start_count:
            return AgentStatus.ACTIVE
        return AgentStatus.INACTIVE

    def mark_as_active(self) -> None:
        listener = self.connected_listener
        # Without a listener the agent is UNREACHABLE for good.
        if listener is not None:
            self._active_in_run = listener._start_count

    def mark_as_inactive(self) -> None:
        self._active_in_run = None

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
            "supported_capabilities": sorted(self.supported_capabilities),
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
