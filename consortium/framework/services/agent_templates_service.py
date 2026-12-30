import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.agent_template_models import AgentTemplateSort
    from consortium.framework.objects.agent_template_objects import (
        AgentTemplateProtocol,
    )


class AgentTemplatesServiceProtocol(Protocol):
    """Gives access to the agent templates of extensions and remote providers."""

    @abstractmethod
    def get(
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
    def get_by_label(self, label: str) -> AgentTemplateProtocol:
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
    def get_all_by_compatible_listener_type(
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
    def get_all(
        self,
        agent_type: str | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AgentTemplateSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[AgentTemplateProtocol]:
        """Returns the agent templates that match every filter, sorted and then paged.

        Without arguments, every agent template is returned, those of remote providers
        included, ordered by label.

        Args:
            agent_type: Only agent templates of this agent type.
            ids: Only agent templates with these IDs. An empty collection matches no
                agent templates. IDs that no agent template has, and values that are not
                valid UUIDs, are left out.
            id_prefix: Only agent templates whose ID starts with this. Case and hyphens
                do not matter. A prefix that no UUID can have matches no agent
                templates.
            search: Only agent templates whose label, name or description contains this
                text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `label` and `name`
                each ignores case. Agent templates with the same value are ordered by
                ID.
            limit: The most agent templates to return. When `None`, all matching agent
                templates are returned.
            offset: How many matching agent templates to skip, in the order of `sort`.
                Agent templates loaded or unloaded between two calls can shift a page.

        Returns:
            The matching agent templates. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """
