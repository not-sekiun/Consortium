import uuid
from abc import abstractmethod
from collections.abc import AsyncGenerator, Collection, Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from consortium.api.models.agent_models import AgentSort
    from consortium.api.models.enums import AgentStatus
    from consortium.framework._core.memory_bounded_buffer import END_OF_STREAM
    from consortium.framework.agents.agent_message_models import (
        Payload,
        RegistrationMessageModel,
        TaskInputMessageModel,
        TaskLaunchMessageModel,
        TaskOutputMessageModel,
    )
    from consortium.framework.objects.agent_objects import AgentProtocol


class ConnectedAgentsServiceProtocol(Protocol):
    """Manages the agents connected to a listener, their tasks and their messages.

    It only gives access to agents that are connected to the listener it belongs to.
    Getting the next task message of an agent and submitting a result also check the
    agent in. Draining task messages does not.
    """

    @abstractmethod
    async def register(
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
        supported_capabilities: list[str] | None = None,
    ) -> AgentProtocol:
        """Register a new agent with this listener and emit an `AGENT_REGISTERED`
        event.

        Give the agent's reported details either as a whole `registration_message` or as
        individual fields. Nothing the agent reports is verified by the server, so treat
        the details as claims about the host rather than as facts.

        Args:
            registration_message: The registration details reported by the agent. When
                given, it supplies every reported field and the individual arguments
                below are ignored, except `name` and `description`.
            payload_id: The payload ID of the payload that the agent is using to connect
                to the listener.
            agent_type: The name of the agent type to register the agent as. When
                `None`, the type recorded on the payload is used.
            name: The human-readable name of the agent. When `None`, a random name is
                generated.
            description: A description of the agent.
            endpoint: A human-readable representation of the network endpoint that
                uniquely identifies the agent.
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

        Raises:
            AgentTypeResolutionError: Raised if the agent type cannot be resolved from
                the reported payload ID or agent type.
            AgentCreationParameterTypeError: Raised if a parameter has an invalid type,
                or holds text that UTF-8 cannot encode.
            ListenerNotFoundError: Raised if this listener has been deleted.
            AgentRegistrationDeniedError: Raised if an `ON_REGISTERED` hook on the
                agent's handler denies registration.

        Returns:
            The registered agent object.
        """

    @abstractmethod
    async def deregister(self, agent_id: str | uuid.UUID) -> None:
        """Deregister an agent connected to this listener and emit an
        `AGENT_DEREGISTERED` event.

        The agent's unfinished tasks are stopped and end as `ERRORED` shortly after this
        returns. Their records are kept.

        Args:
            agent_id: The agent ID of the agent to deregister.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
        """

    @abstractmethod
    def check_in(self, agent_id: str | uuid.UUID) -> None:
        """Check in an agent connected to this listener. This updates the agent's last
        check-in time, marks it as active and emits an `AGENT_CHECKED_IN` event.

        Args:
            agent_id: The agent ID of the agent to check in.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
        """

    @abstractmethod
    async def get_next_task_message(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None | END_OF_STREAM:
        """Get the next task message produced by a running capability for a specific task
        on an agent connected to this listener.

        Args:
            agent_id: The agent ID of the agent to read the task message from.
            task_id: The task ID of the running task whose next message to read.
            timeout: Maximum time in seconds to wait for the next message. If None, waits
                indefinitely. If 0, polls without blocking.

        Returns:
            The next task message produced by the task's capability, `None` if the timeout
            elapsed before a message was produced (poll again), or
            `consortium.framework.channels.END_OF_STREAM` if the capability has finished
            and all its messages have been read, or the agent was removed (move on).

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
            AgentTaskNotFoundError: Raised if the task with the specified task ID is not
                found on the agent.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.

        Note:
            Reading a task message counts as the agent making contact, so this performs an
            automatic check-in.
        """

    @abstractmethod
    async def get_next_task_message_sequential(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        """Get the next task message from the earliest running capability of an agent
        connected to this listener.

        Messages are drained from the earliest started capability until it completes
        before moving on to the next one, preserving a strict per-capability ordering.

        Args:
            agent_id: The agent ID of the agent to read the task message from.
            timeout: Maximum time in seconds to wait for the next message, spanning both
                the wait for a capability to start and the wait for it to produce a
                message. If None, waits indefinitely. If 0, polls without blocking.

        Returns:
            The next task message from the earliest running capability, or None if the
            timeout elapsed before a message was produced.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist, is not connected to
                this listener, or is removed while waiting.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.

        Note:
            Reading a task message counts as the agent making contact, so this performs an
            automatic check-in.
        """

    @abstractmethod
    async def get_next_task_message_any(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        """Get the next task message from any running capability of an agent connected to
        this listener.

        Does not wait for one capability to finish before reading from the next. When
        several have messages waiting, those of the earliest started one come first.

        Args:
            agent_id: The agent ID of the agent to read the task message from.
            timeout: Maximum time in seconds to wait for the next message, spanning both
                the wait for a capability to start and the wait for one to produce a
                message. If None, waits indefinitely. If 0, polls without blocking.

        Returns:
            The next task message from any running capability, or None if the timeout
            elapsed before a message was produced.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist, is not connected to
                this listener, or is removed while waiting.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.

        Note:
            Reading a task message counts as the agent making contact, so this performs an
            automatic check-in.
        """

    @abstractmethod
    def drain_task_messages(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Drain task messages from a specific running task of an agent connected to this
        listener until it completes.

        Yields each message produced by the task's capability in order, terminating when
        the capability finishes or the agent is removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.
            task_id: The task ID of the running task whose messages to drain.

        Yields:
            Each task message produced by the task's capability, in the order produced.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
            AgentTaskNotFoundError: Raised if the task with the specified task ID is not
                found on the agent.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    def drain_task_messages_sequential(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Drain task messages from an agent connected to this listener one capability at
        a time.

        Yields messages from the earliest started capability until it completes before
        moving on to the next one, preserving a strict per-capability ordering. Waits for
        new capabilities to start as needed, and ends when the agent is removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.

        Yields:
            Each task message, drained from the earliest running capability first.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    def drain_task_messages_any(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Drain task messages from any running capability of an agent connected to this
        listener.

        Does not wait for one capability to finish before reading from the next. When
        several have messages waiting, those of the earliest started one come first.
        Waits for new capabilities to start as needed, and ends when the agent is
        removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.

        Yields:
            Each task message, from whichever running capability has one waiting.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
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
        """Submit a result from an agent connected to this listener. This method
        performs an automatic check-in and delivers the result to the task if it is
        running.

        Waits while the task has too many output messages that were not handled yet.

        Give the agent's reported result either as a whole `task_output_message` or as
        individual fields.

        Args:
            agent_id: The agent ID of the agent submitting the result.
            task_output_message: The task output message reported by the agent,
                identifying the task it belongs to and carrying any result data and
                binary payload. When given, the individual field arguments below are
                ignored.
            task_id: The task ID that this result corresponds to. Required when
                `task_output_message` is not given.
            success: Whether the task was successful. Required when
                `task_output_message` is not given.
            message: A message describing the result.
            data: The result data.
            payload: An optional binary payload associated with the result.

        Returns:
            `True` if the output message was delivered to a running task, or `False` if
            it was logged and dropped because the task is not running (for example
            not yet collected by the agent, completed, cancelled, or unknown).

        Raises:
            ValueError: Raised if neither `task_output_message` nor both of `task_id`
                and `success` were given, or if a field is invalid, for example when
                `data` is not JSON or `payload` is not a supported binary type.
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.
        """

    @abstractmethod
    def get_all(
        self,
        agent_type: str | None = None,
        status: AgentStatus | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentSort = "datetime_first_checked_in",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[AgentProtocol]:
        """Get the agents connected to this listener that match every filter, sorted and
        then paged.

        Without arguments, every agent connected to this listener is returned, in the
        order they first checked in.

        Args:
            agent_type: Only agents of this agent type.
            status: Only agents in this status.
            ids: Only agents with these IDs. An empty collection matches no agents.
                IDs that no agent has, and values that are not valid UUIDs, are left
                out.
            id_prefix: Only agents whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no agents.
            search: Only agents whose name, description, hostname, user, remote IP or
                local IP contains this text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores
                case. Agents with the same value are ordered by ID.
            limit: The most agents to return. When `None`, all matching agents are
                returned.
            offset: How many matching agents to skip, in the order of `sort`.
                Agents registered, removed or changed between two calls can shift a page.

        Returns:
            The matching agents. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get(self, agent_id: str | uuid.UUID) -> AgentProtocol:
        """Get an agent by its agent ID, validating it is connected to this listener.

        Args:
            agent_id: The agent ID of the agent to retrieve.

        Raises:
            AgentNotFoundError: Raised if the agent does not exist or is not connected
                to this listener.

        Returns:
            The agent with the specified agent ID.
        """
