from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.agents.base_agent_handler import BaseAgentHandler


class AgentHandlersServiceProtocol(Protocol):
    """Gives access to the loaded agent handlers."""

    @abstractmethod
    def get_all_agent_handlers(self) -> list[BaseAgentHandler]:
        """Returns all currently loaded agent handlers.

        Returns:
            A list of all loaded agent handlers. Empty if none are loaded.
        """

    @abstractmethod
    def get_agent_handler_by_agent_type(self, agent_type: str) -> BaseAgentHandler:
        """Returns the loaded agent handler that owns an agent type.

        Args:
            agent_type: The agent type to find the handler of.

        Returns:
            The agent handler that owns the agent type.

        Raises:
            AgentHandlerNotFoundError: If no loaded agent handler owns the agent type.
        """
