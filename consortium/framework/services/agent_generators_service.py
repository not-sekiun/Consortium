import uuid
from abc import abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentGenerator
    from consortium.framework.objects.agent_generator_objects import (
        AgentGeneratorProtocol,
    )


class AgentGeneratorsServiceProtocol(Protocol):
    """Creates, runs and manages agent generators."""

    @abstractmethod
    def get_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
    ) -> AgentGeneratorProtocol:
        """Returns an agent generator by its ID.

        Args:
            agent_generator_id: The ID of the agent generator to
                retrieve.

        Returns:
            The requested agent generator.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
        """

    @abstractmethod
    def get_all_agent_generators(
        self,
    ) -> Sequence[AgentGeneratorProtocol]:
        """Returns all agent generators currently held by the service.

        Returns:
            All agent generators. Empty if none exist.
        """

    @abstractmethod
    def create_agent_generator_from_agent_template_by_agent_template_id(
        self,
        agent_template_id: str | uuid.UUID,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> AgentGeneratorProtocol:
        """Creates and registers a new agent generator from the specified agent template.

        Emits an `AGENT_GENERATOR_CREATED` event.

        Args:
            agent_template_id: The ID of the agent template to create
                the agent generator from.
            parameters: Build parameters to pass to the agent template
                when creating the agent generator.
            name: An optional display name for the new agent generator.
                If omitted, a random human-readable name is generated.
            description: An optional description for the new agent generator.

        Returns:
            The newly created agent generator instance.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID is found.
            MissingRequiredAgentTemplateOptionError: If a required template option is
                absent from parameters.
            AgentTemplateOptionNotFoundError: If parameters contains an option name the
                template does not declare.
            AgentTemplateOptionValueValidationError: If a parameter value fails type or
                constraint validation.
            AgentTemplateValidatingFunctionError: If the template's validating function
                rejects the resolved option set.
            AgentGeneratorCreationParameterTypeError: If `name` is not a string, or if
                `description` or the resolved `parameters` fail type validation when the
                agent generator instance is constructed.
            AgentGeneratorAlreadyExistsError: If the template produced an ID that is
                already registered.

        Note that every option validation error above is raised by the template before
        the agent generator is instantiated, so nothing is registered and no
        `AGENT_GENERATOR_CREATED` event is emitted when one occurs.
        """

    @abstractmethod
    def add_agent_generator(self, agent_generator: BaseAgentGenerator) -> None:
        """Adds an already-instantiated agent generator to the service.

        Unlike `create_agent_generator_from_agent_template_by_agent_template_id`, this
        method accepts a pre-built agent generator instance rather than creating one from
        a template. Emits an `AGENT_GENERATOR_ADDED` event.

        Args:
            agent_generator: The agent generator instance to add.

        Raises:
            AgentGeneratorAlreadyExistsError: If an agent generator with the same ID is
                already registered.
        """

    @abstractmethod
    def remove_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
    ) -> None:
        """Removes an agent generator from the service.

        Emits an `AGENT_GENERATOR_REMOVED` event. The agent generator must not currently
        be running; stop it first before removing.

        Args:
            agent_generator_id: The ID of the agent generator to
                remove.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
            AgentGeneratorAlreadyRunningError: If the agent generator is running,
                starting or stopping, or its last run goes on after it was stopped.
        """

    @abstractmethod
    def update_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        parameters: dict[str, Any] | None = None,
    ) -> AgentGeneratorProtocol:
        """Updates the name, description, and/or parameters of an agent generator.

        Parameter updates are applied atomically: if validation of any parameter fails,
        no other updates are applied. When `parameters` is provided, missing keys are
        back-filled from the existing parameter set so only the specified fields change.
        Emits an `AGENT_GENERATOR_UPDATED` event when at least one field changes.

        Args:
            agent_generator_id: The ID of the agent generator to
                update.
            name: The new display name. When `None`, the name is not
                changed.
            description: The new description. When `None`, the description
                is not changed.
            parameters: A partial or full mapping of parameter
                names to new values. When `None`, parameters are not changed.

        Returns:
            The updated agent generator instance.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
            AgentGeneratorAlreadyRunningError: If a parameter update is attempted while
                the agent generator is starting, running or stopping, or its last run
                goes on after it was stopped.
            InvalidAgentGeneratorParameterNameError: If a key in `parameters` is not a
                valid parameter for the creating agent template.
            InvalidAgentGeneratorParameterValueError: If a value in `parameters` fails
                validation against the creating agent template.
            MissingRequiredAgentTemplateOptionError: If a required option is in neither
                `parameters` nor the existing parameters, because a remote provider
                added it to its agent template.
            AgentTemplateValidatingFunctionError: If the creating agent template's
                validating function rejects the resolved parameter set.
            AgentGeneratorCreationParameterTypeError: If the resolved parameter set
                fails type validation while the replacement agent generator is
                constructed.
        """

    @abstractmethod
    async def start_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Starts an agent generator by its ID.

        Emits an `AGENT_GENERATOR_STARTED` event after starting. When its run later ends
        without being stopped or cancelled, an `AGENT_GENERATOR_COMPLETED`,
        `AGENT_GENERATOR_RUNTIME_ERRORED` or `AGENT_GENERATOR_FATAL` event is emitted.

        Args:
            agent_generator_id: The ID of the agent generator to
                start.
            blocking: If `True`, waits until the agent generator has fully
                started before returning. Defaults to `False`.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
            AgentGeneratorAlreadyRunningError: If the agent generator is already in a
                running state.
            AgentGeneratorStartError: If the agent generator fails to start, or does not
                start within its time limit.
            AgentGeneratorFatalError: If an unhandled exception escapes the agent
                generator's `on_started` hook, leaving it in a fatal state.
        """

    @abstractmethod
    async def stop_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Stops an agent generator by its ID.

        Emits an `AGENT_GENERATOR_STOPPED` event after stopping.

        Args:
            agent_generator_id: The ID of the agent generator to
                stop.
            blocking: If `True`, waits until the agent generator has fully
                stopped before returning. Defaults to `False`.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
            AgentGeneratorNotRunningError: If the agent generator is not currently
                running.
            AgentGeneratorStopError: If the agent generator fails to stop cleanly, or does not
                stop within its time limit.
            AgentGeneratorFatalError: If an unhandled exception escapes the agent
                generator's `on_stopped` hook, leaving it in a fatal state.
        """

    @abstractmethod
    async def cancel_agent_generator_by_agent_generator_id(
        self,
        agent_generator_id: str | uuid.UUID,
        blocking: bool = False,
    ) -> None:
        """Cancels an agent generator by its ID, forcibly aborting it.

        Unlike stopping, cancellation does not wait for the agent generator to finish
        its current operation cleanly. It also ends a run that goes on after it was
        stopped. Emits an `AGENT_GENERATOR_CANCELLED` event.

        Args:
            agent_generator_id: The ID of the agent generator to
                cancel.
            blocking: If `True`, waits until the agent generator has fully
                stopped before returning. Defaults to `False`.

        Raises:
            AgentGeneratorNotFoundError: If no agent generator with the given ID exists.
            AgentGeneratorNotRunningError: If the agent generator is not currently
                running and no run of it goes on after it was stopped.
            AgentGeneratorStopError: If the agent generator does not end within 30
                seconds of being cancelled.
            AgentGeneratorFatalError: If an unhandled exception escapes the agent
                generator's `on_cancelled` hook, leaving it in a fatal state.
        """
