import uuid

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the agent profiles in the shared extension registry. The extensions
# service is the only thing that loads and unloads extensions.
#
# The agent profiles service is an internal service that is meant to only be
# accessed by the server's internal services, plugins, and event hooks. The external
# forward facing REST API should not have access to this service.
class AgentProfilesService:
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
        return "Agent Profiles Service"

    def __repr__(self) -> str:
        return "AgentProfilesService()"

    @log_and_propagate_error_on_service_method
    def get_all_agent_profiles(self) -> list[AgentProfile]:
        """Returns all currently loaded agent profiles.

        Returns:
            A list of all loaded agent profiles. Empty if none are
                loaded.
        """
        agent_profiles = self._extension_registry.get_extensions(
            self._agent_profile_kind
        )
        self._logger.debug(
            "Retrieved all agent profiles ({} retrieved)",
            len(agent_profiles),
        )
        return agent_profiles

    @log_and_propagate_error_on_service_method
    def get_agent_profile_by_agent_profile_id(
        self, agent_profile_id: str | uuid.UUID
    ) -> AgentProfile:
        """Returns a loaded agent profile by its ID.

        Args:
            agent_profile_id: The ID of the agent profile to retrieve.

        Returns:
            The requested agent profile.

        Raises:
            AgentProfileNotFoundError: If no agent profile with the given ID is
                registered.
        """
        agent_profile = self._extension_registry.get_extension_by_id(
            self._agent_profile_kind, agent_profile_id
        )
        self._logger.debug("Retrieved agent profile: {!r}", agent_profile)
        return agent_profile
