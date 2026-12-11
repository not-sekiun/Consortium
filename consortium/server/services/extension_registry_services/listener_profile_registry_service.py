import uuid

from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    ListenerProfileLoadingError,
)
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.extension_registry_services.extension_registry_service import (
    ExtensionRegistryService,
)


class ListenerProfileRegistryService(
    ExtensionRegistryService[
        ListenerProfile,
        ListenerProfileLoadingError,
    ],
):
    def _get_extension_id(self, extension: ListenerProfile) -> uuid.UUID:
        return extension.listener_profile_id
