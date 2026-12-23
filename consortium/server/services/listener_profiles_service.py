import uuid

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.listener_profile_kind import (
    ListenerProfileKind,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the listener profiles in the shared extension registry. The
# extensions service is the only thing that loads and unloads extensions.
#
# The listener profiles service is an internal service that is meant to only be
# accessed by the server's internal services, plugins, and event hooks. The external
# forward facing REST API does not have access to this service.
class ListenerProfilesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        listener_profile_kind: ListenerProfileKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._listener_profile_kind = listener_profile_kind
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Listener Profiles Service"

    def __repr__(self) -> str:
        return "ListenerProfilesService()"

    @log_and_propagate_error_on_service_method
    def get_all_listener_profiles(self) -> list[ListenerProfile]:
        """Returns all currently loaded listener profiles.

        Returns:
            A list of all loaded listener profiles. Empty if
                none are loaded.
        """
        listener_profiles = self._extension_registry.get_extensions(
            self._listener_profile_kind
        )
        self._logger.debug(
            "Retrieved all listener profiles ({} retrieved)",
            len(listener_profiles),
        )
        return listener_profiles

    @log_and_propagate_error_on_service_method
    def get_listener_profile_by_listener_profile_id(
        self,
        listener_profile_id: str | uuid.UUID,
    ) -> ListenerProfile:
        """Returns a loaded listener profile by its ID.

        Args:
            listener_profile_id: The ID of the listener profile to
                retrieve.

        Returns:
            The requested listener profile.

        Raises:
            ListenerProfileNotFoundError: If no listener profile with the given ID is
                registered.
        """
        listener_profile = self._extension_registry.get_extension_by_id(
            self._listener_profile_kind, listener_profile_id
        )
        self._logger.debug("Retrieved listener profile: {!r}", listener_profile)
        return listener_profile
