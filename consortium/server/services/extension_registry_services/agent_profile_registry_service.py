import uuid

from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileLoadingError,
)
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extension_registry_services.extension_registry_service import (
    ExtensionRegistryService,
)


class AgentProfileRegistryService(
    ExtensionRegistryService[AgentProfile, AgentProfileLoadingError],
):
    def _get_extension_id(self, extension: AgentProfile) -> uuid.UUID:
        return extension.agent_profile_id
