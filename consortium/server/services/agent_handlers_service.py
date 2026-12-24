from loguru import logger

from consortium.framework.agents.base_agent_handler import BaseAgentHandler
from consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the agent handlers in the shared extension registry. The extensions
# service is the only thing that loads and unloads extensions.
class AgentHandlersService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        agent_handler_kind: AgentHandlerKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._agent_handler_kind = agent_handler_kind
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Agent Handlers Service"

    def __repr__(self) -> str:
        return "AgentHandlersService()"

    @log_and_propagate_error_on_service_method
    def get_all_agent_handlers(self) -> list[BaseAgentHandler]:
        """Returns all currently loaded agent handlers.

        Returns:
            A list of all loaded agent handlers. Empty if none are loaded.
        """
        agent_handlers = self._extension_registry.get_extensions(
            self._agent_handler_kind
        )
        self._logger.debug(
            "Retrieved all agent handlers ({} retrieved)",
            len(agent_handlers),
        )
        return agent_handlers

    @log_and_propagate_error_on_service_method
    def get_agent_handler_by_agent_type(self, agent_type: str) -> BaseAgentHandler:
        """Returns the loaded agent handler that owns an agent type.

        Args:
            agent_type: The agent type to find the handler of.

        Returns:
            The agent handler that owns the agent type.

        Raises:
            AgentHandlerNotFoundError: If no loaded agent handler owns the agent type.
        """
        for agent_handler in self._extension_registry.get_extensions(
            self._agent_handler_kind
        ):
            if agent_handler.agent_type == agent_type:
                self._logger.debug("Retrieved agent handler: {!r}", agent_handler)
                return agent_handler
        raise AgentHandlerNotFoundError(extension_id=agent_type)
