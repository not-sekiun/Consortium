import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Protocol

# Imported for annotations only, so importing the server API never imports agent code
# (which still depends on server internals) at runtime.
if TYPE_CHECKING:
    from consortium.framework.agents import BaseAgentGenerator, BaseAgentTemplate


class AgentGeneratorsAPI(Protocol):
    """Create and find agent generators from an extension.

    Reach it as `self.server.agent_generators`. An agent generator is a configured
    agent build, created from an agent template that a loaded agent profile provides;
    the template checks the parameters before anything is created.

    IDs can be passed as a `uuid.UUID` or as its string form.
    """

    @abstractmethod
    def get_all(self) -> list[BaseAgentGenerator]:
        """Return every agent generator on the server.

        Returns:
            The agent generators, in the order they were added. Empty if there are
            none.
        """

    @abstractmethod
    def get(self, agent_generator_id: str | uuid.UUID) -> BaseAgentGenerator:
        """Return the agent generator with the given ID.

        Args:
            agent_generator_id: The generator's `agent_generator_id`.

        Raises:
            NotFoundError: If no agent generator has that ID.
        """

    @abstractmethod
    def get_all_templates(self) -> list[BaseAgentTemplate]:
        """Return the agent templates of every loaded agent profile.

        A template's `label` is stable across restarts, unlike its
        `agent_template_id`, so look templates up by label when the choice is saved or
        configured.

        Returns:
            The templates. Empty if no agent profile is loaded.
        """

    @abstractmethod
    def create_from_template(
        self,
        template_id: str | uuid.UUID,
        *,
        parameters: dict[str, Any],
        name: str | None = None,
        description: str = "",
    ) -> BaseAgentGenerator:
        """Create an agent generator from an agent template and add it to the server.

        Emits an `AGENT_GENERATOR_CREATED` event. The template validates `parameters`
        first. If it rejects them, nothing is created and no event is emitted.

        Args:
            template_id: The `agent_template_id` of the template to create from.
            parameters: The template's build option values, by option name.
            name: A display name. A random readable name is generated if omitted.
            description: A free-text description.

        Returns:
            The new agent generator.

        Raises:
            NotFoundError: If no agent template has that ID.
            AgentTemplateOptionError: If the template rejects `parameters`: a required
                option is missing, an option is unknown, a value is invalid, or the
                template's own validation fails. The subclass and message say which.
        """


__all__ = ["AgentGeneratorsAPI"]
