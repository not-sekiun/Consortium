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
    from consortium.framework.objects.task_objects import Task


class AgentsServiceProtocol(Protocol):
    """Manages every agent on the server, its tasks and its messages."""

    @abstractmethod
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
    ) -> AgentProtocol:
        """Registers a new agent and emits an `AGENT_REGISTERED` event.

        Give the agent's reported details either as a whole `registration_message` or as
        individual fields.

        Args:
            listener_id: The ID of the listener this agent is connecting through.
            registration_message: The registration details reported by the agent. When
                given, it supplies every reported field and the individual arguments
                below are ignored, except `name` and `description`. Nothing an agent
                reports is verified by the server, so treat the contents as claims
                rather than as facts.
            payload_id: The ID of the payload that generated this agent. When `None`, the
                agent is not attributed to any payload.
            agent_type: The agent type name. When `None`, the server uses the type
                recorded on the payload identified by `payload_id`.
            name: A human-readable display name for the agent. When `None`, a random
                name is generated.
            description: A short human-readable description of the agent. Defaults
                to an empty string when omitted.
            endpoint: A human-readable string identifying the agent's network endpoint.
                Defaults to an empty string when omitted.
            user: The OS username the agent process is running as. When `None`, the
                running user is unknown.
            is_admin: Whether the agent is running with administrator or root privileges.
                When `None`, the privilege level is unknown.
            os: The name of the host operating system (for example "Windows"). When
                `None`, the OS is unknown.
            version: The version string of the host operating system. When `None`, the
                version is unknown.
            arch: The CPU architecture of the host system (for example "x86_64"). When
                `None`, the architecture is unknown.
            pid: The process ID of the agent on its host. When `None`, the PID is
                unknown.
            locale: The locale string of the host system (for example "en_US"). When
                `None`, the locale is unknown.
            remote_ip: The IP address the agent is reachable at. When `None`, the remote
                address is unknown.
            local_ip: The local IP address of the agent's host as seen by the agent
                itself. When `None`, the local address is unknown.
            hostname: The hostname of the agent's host. When `None`, the hostname is
                unknown.
            agent_data: Arbitrary key-value pairs carrying agent-specific metadata not
                covered by the other fields. When `None`, no extra metadata is stored.

        Returns:
            The newly registered agent instance.

        Raises:
            AgentCreationParameterTypeError: If any of the provided parameters is not of
                the type the agent expects, or holds text that UTF-8 cannot encode.
            ListenerNotFoundError: If no listener with the given `listener_id` is
                registered.
            AgentTypeResolutionError: If the agent's type cannot be resolved, either
                because neither `payload_id` nor `agent_type` was provided, because
                `payload_id` does not correspond to a known payload, or because
                no loaded agent handler owns the agent type.
            AgentRegistrationDeniedError: If an `ON_REGISTERED` hook on the agent's
                handler denies registration.
        """

    @abstractmethod
    async def deregister(self, agent_id: str | uuid.UUID) -> None:
        """Removes a registered agent from the service and emits an `AGENT_DEREGISTERED` event.

        The agent's unfinished tasks are stopped and end as `ERRORED` shortly after this
        returns. Their records are kept.

        Args:
            agent_id: The ID of the agent to deregister.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
        """

    @abstractmethod
    async def delete(self, agent_id: str | uuid.UUID) -> None:
        """Deletes a registered agent from the service and emits an `AGENT_DELETED` event.

        Unlike `deregister`, which reflects an agent that has left of
        its own accord, this is an operator-initiated removal of the agent regardless of
        whether it is still active. The agent's unfinished tasks are stopped and end as
        `ERRORED` shortly after this returns. Their records are kept.

        Args:
            agent_id: The ID of the agent to delete.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
        """

    @abstractmethod
    def check_in(self, agent_id: str | uuid.UUID) -> None:
        """Records a check-in from an agent, updating its last activity timestamp and marking it active.

        Emits an `AGENT_CHECKED_IN` event.

        Args:
            agent_id: The ID of the agent checking in.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
        """

    @abstractmethod
    async def get_next_task_message(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None | END_OF_STREAM:
        """Get the next task message produced by a running capability of an agent for a
        specific task.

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
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found.
            AgentTaskNotFoundError: Raised if the task with the specified task ID is not
                found on the agent.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    async def get_next_task_message_sequential(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        """Get the next task message from the earliest running capability of an agent.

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
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found, or is removed while waiting.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    async def get_next_task_message_any(
        self,
        agent_id: str | uuid.UUID,
        timeout: float | None = None,
    ) -> TaskLaunchMessageModel | TaskInputMessageModel | None:
        """Get the next task message from any running capability of an agent.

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
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found, or is removed while waiting.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    def drain_task_messages(
        self,
        agent_id: str | uuid.UUID,
        task_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Drain task messages from a specific running task of an agent until it completes.

        Yields each message produced by the task's capability in order, terminating when
        the capability finishes or the agent is removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.
            task_id: The task ID of the running task whose messages to drain.

        Yields:
            Each task message produced by the task's capability, in the order produced.

        Raises:
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found.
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
        """Drain task messages from an agent one capability at a time.

        Yields messages from the earliest started capability until it completes before
        moving on to the next one, preserving a strict per-capability ordering. Waits for
        new capabilities to start as needed, and ends when the agent is removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.

        Yields:
            Each task message, drained from the earliest running capability first.

        Raises:
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found.
            TasksDatabaseError: Raised if the task cannot be read or updated in the
                database. An unread message can still be read afterwards.
        """

    @abstractmethod
    def drain_task_messages_any(
        self,
        agent_id: str | uuid.UUID,
    ) -> AsyncGenerator[TaskLaunchMessageModel | TaskInputMessageModel]:
        """Drain task messages from any running capability of an agent.

        Does not wait for one capability to finish before reading from the next. When
        several have messages waiting, those of the earliest started one come first.
        Waits for new capabilities to start as needed, and ends when the agent is
        removed.

        Args:
            agent_id: The agent ID of the agent to drain task messages from.

        Yields:
            Each task message, from whichever running capability has one waiting.

        Raises:
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found.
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
        """Dispatch a task output message for a running task on an agent.

        Waits while the task has too many output messages that were not handled yet.

        Give the agent's reported result either as a whole `task_output_message` or as
        individual fields.

        Args:
            agent_id: The agent ID of the agent to submit the result
                for.
            task_output_message: The task output message reported by the agent,
                identifying the task it belongs to and carrying any result data and
                binary payload. When given, the individual field arguments below are
                ignored.
            task_id: The task ID of the task to submit the result for. Required when
                `task_output_message` is not given.
            success: Whether the task was successful. Required when
                `task_output_message` is not given.
            message: A message describing the result.
            data: The result data.
            payload: Optional binary payload associated with the result.

        Returns:
            `True` if the output message was delivered to a running task, or `False` if
            it was logged and dropped because the task is not running (for example
            not yet collected by the agent, completed, cancelled, or unknown).

        Raises:
            ValueError: Raised if neither `task_output_message` nor both of `task_id`
                and `success` were given, or if a field is invalid, for example a
                `task_id` that is not a valid UUID or `data` that is not JSON.
            AgentNotFoundError: Raised if the agent with the specified agent ID is not
                found.
        """

    @abstractmethod
    def get(self, agent_id: str | uuid.UUID) -> AgentProtocol:
        """Returns a registered agent by its ID.

        Args:
            agent_id: The ID of the agent to retrieve.

        Returns:
            The agent with the specified ID.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
        """

    @abstractmethod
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
    ) -> Sequence[AgentProtocol]:
        """Returns the agents that match every filter, sorted and then paged.

        Without arguments, every registered agent is returned, in the order they first
        checked in.

        Args:
            agent_type: Only agents of this agent type.
            status: Only agents in this status.
            listener_id: Only agents connected to this listener. A value that is not a
                valid UUID matches no agents.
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
    async def task(
        self,
        agent_id: str | uuid.UUID,
        command: str,
        arguments: dict[str, Any],
    ) -> Task:
        """Queues a command for execution on the specified agent and emits an `AGENT_TASKED` event.

        The tasking is validated before any task is created. When validation rejects it
        no task is registered and no `AGENT_TASKED` event is emitted, the relevant
        exception below is raised instead. A capability that fails to start is reported
        through its task, which ends as `ERRORED`.

        Args:
            agent_id: The ID of the agent to task.
            command: The name of the command to execute on the agent.
            arguments: The arguments to pass along with the command. Omitted optional
                options are filled in from their declared defaults.

        Returns:
            The newly created task object representing the queued command.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
            AgentCapabilityNotFoundError: If command does not name a capability of the
                agent's handler.
            MissingRequiredAgentCapabilityOptionError: If a required option is absent
                from arguments.
            AgentCapabilityOptionNotFoundError: If arguments contains an unknown option
                name.
            AgentCapabilityOptionValueValidationError: If an argument value fails type or
                constraint validation.
            AgentCapabilityValidatingFunctionError: If the capability's validating
                function rejects the resolved argument set.
            TasksDatabaseError: If the task could not be recorded.
        """

    @abstractmethod
    async def cancel_task(self, task_id: str | uuid.UUID) -> None:
        """Cancels a queued or running task so it ends as `CANCELLED`.

        The task's capability is stopped, and the task ends shortly after this returns. A
        result that the capability produced before the cancellation still wins. The agent
        is not told, so work it has already begun goes on.

        Args:
            task_id: The ID of the task to cancel.

        Raises:
            TaskNotFoundError: If no task with the given ID exists.
            TaskNotCancellableError: If the task has already finished.
            TasksDatabaseError: If looking the task up fails.
        """

    @abstractmethod
    def update(
        self,
        agent_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> AgentProtocol:
        """Updates the name and/or description of a registered agent.

        Emits an `AGENT_UPDATED` event when at least one field changes. Passing `None`
        for a field leaves it unchanged.

        Args:
            agent_id: The ID of the agent to update.
            name: The new display name for the agent. When `None`, the
                name is not changed.
            description: The new description for the agent. When `None`,
                the description is not changed.

        Returns:
            The updated agent instance.

        Raises:
            AgentNotFoundError: If no agent with the given ID is registered.
        """
