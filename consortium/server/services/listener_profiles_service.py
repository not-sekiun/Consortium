import pathlib
import uuid

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.extension_kinds.listener_profile_kind import (
    ListenerProfileKind,
)
from consortium.server.services.extension_registry_services.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions_service import ExtensionsService
from consortium.server.utils import log_and_propagate_error_on_service_method


# A typed view over the listener profiles in the shared extension registry. The
# extensions service is the only thing that loads and unloads extensions; the load,
# unload and reload methods here are temporary delegates to it.
#
# The listener profiles service is an internal service that is meant to only be
# accessed by the server's internal services, plugins, and event hooks. The external
# forward facing REST API does not have access to this service.
class ListenerProfilesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        listener_profile_kind: ListenerProfileKind,
        extensions_service: ExtensionsService,
    ) -> None:
        self._extension_registry = extension_registry
        self._listener_profile_kind = listener_profile_kind
        self._extensions_service = extensions_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Listener Profiles Service"

    def __repr__(self) -> str:
        return "ListenerProfilesService()"

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_listener_profile(self, listener_profile: ListenerProfile) -> None:
        """Registers and activates an already-instantiated listener profile.

        Args:
            listener_profile: The listener profile instance to load.

        Raises:
            ListenerProfileAlreadyRegisteredError: If a listener profile with the same
                ID is already registered in the listener profiles service.
            DuplicateListenerProfileLabelError: If an extension with the same label is
                already loaded.
        """
        await self._extensions_service.load_extension(
            loaded=listener_profile, kind=self._listener_profile_kind
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_listener_profile_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> ListenerProfile | None:
        """Loads a listener profile from a directory, registering and activating it.

        Disabled profiles are skipped unless `ignore_enabled_flag` is
        `True`.

        Args:
            directory: Path to the directory
                containing the listener profile project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest. Defaults to `False`.

        Returns:
            The loaded listener profile, or `None` if the
                profile is disabled and the enabled check is not overridden.

        Raises:
            ListenerProfileLoadingError: If the profile cannot be found, imported,
                validated or registered (see
                `ExtensionsService.load_extension_from_directory`).
        """
        return await self._extensions_service.load_extension_from_directory(
            directory=directory,
            kind=self._listener_profile_kind,
            ignore_enabled=ignore_enabled_flag,
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def unload_listener_profile_by_listener_profile_id(
        self,
        listener_profile_id: str | uuid.UUID,
    ) -> None:
        """Deactivates and deregisters a loaded listener profile by its ID.

        Args:
            listener_profile_id: The ID of the listener profile to
                unload.

        Raises:
            ListenerProfileNotFoundError: If no listener profile with the given ID is
                registered.
            ExtensionHasDependentsError: If another loaded extension depends on the
                listener profile.
        """
        listener_profile = self.get_listener_profile_by_listener_profile_id(
            listener_profile_id=listener_profile_id
        )
        await self._extensions_service.unload_extension(label=listener_profile.label)

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def reload_listener_profile_by_listener_profile_id(
        self,
        listener_profile_id: str | uuid.UUID,
        ignore_enabled_flag: bool = False,
    ) -> ListenerProfile | None:
        """Unloads and reloads a listener profile from its original directory.

        If the profile is disabled after reload and `ignore_enabled_flag`
        is `False`, the profile will only be unloaded, not reloaded.

        Args:
            listener_profile_id: The ID of the listener profile to
                reload.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest during reload. Defaults to `False`.

        Returns:
            The reloaded listener profile instance, or `None` if the
                profile was disabled and the enabled check was not overridden.

        Raises:
            ListenerProfileNotFoundError: If no listener profile with the given ID is
                registered.
            ExtensionHasDependentsError: If another loaded extension depends on the
                listener profile.
            ListenerProfileLoadingError: If the profile cannot be loaded again (see
                `ExtensionsService.load_extension_from_directory`).
        """
        listener_profile = self.get_listener_profile_by_listener_profile_id(
            listener_profile_id=listener_profile_id
        )
        return await self._extensions_service.reload_extension(
            label=listener_profile.label, ignore_enabled=ignore_enabled_flag
        )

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
