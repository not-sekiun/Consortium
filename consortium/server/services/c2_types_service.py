from loguru import logger

from consortium.framework.agents.base_agent_type import BaseAgentType
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    AgentTypeNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# The agent types are read off the profiles loaded in the shared extension
# registry each time they are asked for, never kept in an index of their own, so they
# cannot go stale when a profile is unloaded or reloaded.
class C2TypesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        agent_profile_kind: AgentProfileKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._agent_profile_kind = agent_profile_kind
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "C2 Types Service"

    def __repr__(self) -> str:
        return "C2TypesService()"

    @log_and_propagate_error_on_service_method
    def get_all_agent_types(self) -> list[BaseAgentType]:
        """Returns all unique agent types across all loaded agent profiles.

        Returns:
            A deduplicated list of all agent types. Empty if no agent profiles are
            loaded.
        """
        agent_types = []
        for agent_profile in self._extension_registry.get_extensions(
            self._agent_profile_kind
        ):
            if agent_profile.agent_type not in agent_types:
                agent_types.append(agent_profile.agent_type)
        self._logger.debug(
            "Retrieved all agent types ({} agent type(s) retrieved)",
            len(agent_types),
        )
        return agent_types

    @log_and_propagate_error_on_service_method
    def get_agent_type_by_name(self, agent_type_name: str) -> BaseAgentType:
        """Returns an agent type by its name.

        Args:
            agent_type_name: The name of the agent type to retrieve.

        Returns:
            The matching agent type.

        Raises:
            AgentTypeNotFoundError: If no agent type with the given name is registered.
        """
        for agent_type in self.get_all_agent_types():
            if str(agent_type.name) == agent_type_name:
                self._logger.debug(
                    "Retrieved agent type: {!r}",
                    agent_type,
                )
                return agent_type
        raise AgentTypeNotFoundError(agent_type_name=agent_type_name)

    @log_and_propagate_error_on_service_method
    def is_agent_type_registered(self, agent_type_name: str) -> bool:
        """Returns whether an agent type with the given name is currently registered.

        Args:
            agent_type_name: The name of the agent type to check.

        Returns:
            `True` if an agent type with the given name is registered, `False`
            otherwise.
        """
        for agent_type in self.get_all_agent_types():
            if str(agent_type.name) == agent_type_name:
                self._logger.debug(
                    "Checked that agent type '{}' is registered",
                    agent_type_name,
                )
                return True
        self._logger.debug(
            "Checked that agent type '{}' is not registered",
            agent_type_name,
        )
        return False
