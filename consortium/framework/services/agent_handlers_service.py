import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.api.models.extension_models import ExtensionSort
    from consortium.framework.agents.base_agent_handler import BaseAgentHandler


class AgentHandlersServiceProtocol(Protocol):
    """Gives access to the loaded agent handlers."""

    @abstractmethod
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ExtensionSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[BaseAgentHandler]:
        """Returns the loaded agent handlers that match every filter, sorted and then
        paged.

        Without arguments, every loaded agent handler is returned, ordered by label.

        Args:
            ids: Only agent handlers with these IDs. An empty collection matches no
                agent handlers. IDs that no agent handler has, and values that are not
                valid UUIDs, are left out.
            id_prefix: Only agent handlers whose ID starts with this. Case and hyphens
                do not matter. A prefix that no UUID can have matches no agent handlers.
            search: Only agent handlers whose label, name or description contains this
                text, ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `label` and `name`
                each ignores case. Agent handlers with the same value are ordered by ID.
            limit: The most agent handlers to return. When `None`, all matching agent
                handlers are returned.
            offset: How many matching agent handlers to skip, in the order of `sort`.
                Agent handlers loaded or unloaded between two calls can shift a page.

        Returns:
            The matching agent handlers. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get_by_agent_type(self, agent_type: str) -> BaseAgentHandler:
        """Returns the loaded agent handler that owns an agent type.

        Args:
            agent_type: The agent type to find the handler of.

        Returns:
            The agent handler that owns the agent type.

        Raises:
            AgentHandlerNotFoundError: If no loaded agent handler owns the agent type.
        """
