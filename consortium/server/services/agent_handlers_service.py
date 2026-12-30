import uuid
from collections.abc import Collection

from loguru import logger

from consortium.api.models.extension_models import ExtensionSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.agents.base_agent_handler import BaseAgentHandler
from consortium.framework.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
)
from consortium.framework.services.agent_handlers_service import (
    AgentHandlersServiceProtocol,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.utils.collection_utils import filter_sort_and_page_items
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the agent handlers in the shared extension registry. The extensions
# service is the only thing that loads and unloads extensions.
class AgentHandlersService(AgentHandlersServiceProtocol):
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
    def get_all(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ExtensionSort = "label",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[BaseAgentHandler]:
        agent_handlers = self._extension_registry.get_extensions(
            self._agent_handler_kind
        )
        agent_handlers = filter_sort_and_page_items(
            items=agent_handlers,
            get_id=lambda handler: handler.agent_handler_id,
            get_search_texts=lambda handler: (
                handler.label,
                handler.name,
                handler.description,
            ),
            sort_keys={
                "label": lambda handler: handler.label,
                "name": lambda handler: handler.name,
            },
            ids=ids,
            id_prefix=id_prefix,
            search=search,
            sort=sort,
            limit=limit,
            offset=offset,
        )
        self._logger.debug(
            "Retrieved agent handlers ({} retrieved)", len(agent_handlers)
        )
        return agent_handlers

    @log_and_propagate_error_on_service_method
    def get_by_agent_type(self, agent_type: str) -> BaseAgentHandler:
        for agent_handler in self._extension_registry.get_extensions(
            self._agent_handler_kind
        ):
            if agent_handler.agent_type == agent_type:
                self._logger.debug("Retrieved agent handler: {!r}", agent_handler)
                return agent_handler
        raise AgentHandlerNotFoundError(extension_id=agent_type)
