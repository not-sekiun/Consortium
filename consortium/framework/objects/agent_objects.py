import uuid
from abc import abstractmethod
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from pydantic import JsonValue

from consortium.api.models.enums import AgentStatus

if TYPE_CHECKING:
    from loguru import Logger

    from consortium.framework.agents import BaseAgentHandler
    from consortium.framework.listeners import BaseListener


class AgentProtocol(Protocol):
    """An agent registered with the server.

    What an agent reports about its host is not verified by the server.

    Attributes:
        agent_id: The unique ID of the agent.
        agent_handler: The agent handler that runs the agent's tasks.
        agent_type: The name of the agent type the agent is registered as.
        supported_capabilities: The resolved subset of capability names from
            `agent_handler.capabilities` that this agent supports.
        payload_id: The ID of the payload the agent runs from, if it reported one.
        name: The human-readable name of the agent.
        description: A description of the agent.
        endpoint: A human-readable representation of the network endpoint that uniquely
            identifies the agent.
        user: The name of the user account that the agent is running on.
        is_admin: Whether the agent is running with administrator privileges.
        os: The operating system of the agent.
        version: The version of the operating system.
        arch: The architecture of the system.
        pid: The process ID of the agent.
        locale: The locale of the system.
        remote_ip: The remote host address of the agent.
        local_ip: The local host address of the agent.
        hostname: The hostname of the system.
        agent_data: Additional data from the agent.
        logger: The system logger of the agent.
        datetime_first_checked_in: When the agent registered, in UTC.
        datetime_last_checked_in: When the agent last checked in, in UTC.
    """

    agent_id: uuid.UUID
    agent_handler: BaseAgentHandler
    agent_type: str
    supported_capabilities: frozenset[str]
    payload_id: str | None
    name: str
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
    agent_data: dict[str, Any]
    logger: Logger
    datetime_first_checked_in: datetime
    datetime_last_checked_in: datetime

    @property
    @abstractmethod
    def connected_listener(self) -> BaseListener | None:
        """The listener the agent is connected to, or `None` if it was deleted."""

    @property
    @abstractmethod
    def status(self) -> AgentStatus:
        """The status of the agent.

        `ORPHANED` while its listener is not running, `UNREACHABLE` once its listener is
        deleted, and otherwise what the agent was last marked as. After its listener was
        restarted it is `INACTIVE` until it checks in or is marked as active again.
        """

    @abstractmethod
    def mark_as_active(self) -> None:
        """Marks the agent as active."""

    @abstractmethod
    def mark_as_inactive(self) -> None:
        """Marks the agent as inactive. It becomes active when it checks in again."""

    @abstractmethod
    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the agent to a JSON-compatible dictionary."""

    @abstractmethod
    def to_json_reference(self) -> dict[str, JsonValue]:
        """Serializes the ID, name and agent type of the agent, to refer to it from
        other JSON objects.
        """
