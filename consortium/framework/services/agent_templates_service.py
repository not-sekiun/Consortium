import uuid
from abc import abstractmethod
from collections.abc import Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.objects.agent_template_objects import (
        AgentTemplateProtocol,
    )


class AgentTemplatesServiceProtocol(Protocol):
    """Gives access to the agent templates of extensions and remote providers."""

    @abstractmethod
    def get_agent_template_by_agent_template_id(
        self,
        agent_template_id: str | uuid.UUID,
    ) -> AgentTemplateProtocol:
        """Returns an agent template by its ID.

        Args:
            agent_template_id: The ID of the agent template to retrieve.

        Returns:
            The requested agent template.

        Raises:
            AgentTemplateIDNotFoundError: If no agent template with the given ID is
                found.
        """

    @abstractmethod
    def get_agent_template_by_label(self, label: str) -> AgentTemplateProtocol:
        """Returns an agent template by its label.

        Args:
            label: The label of the agent template to retrieve.

        Returns:
            The requested agent template.

        Raises:
            AgentTemplateLabelNotFoundError: If no agent template with the given label
                is found.
        """

    @abstractmethod
    def get_agent_templates_by_compatible_listener_type(
        self, listener_type: str
    ) -> Sequence[AgentTemplateProtocol]:
        """Returns the agent templates that declare a listener type compatible.

        Args:
            listener_type: The listener type to look for in each template's
                `compatible_listener_types`.

        Returns:
            The compatible agent templates, in the order they were loaded, those of
            remote providers last. Empty if there are none.
        """

    @abstractmethod
    def get_all_agent_templates(
        self,
    ) -> Sequence[AgentTemplateProtocol]:
        """Returns all currently available agent templates, those of remote providers
        included.

        Returns:
            A list of all available agent templates. Empty if there are none.
        """
