import pathlib
import uuid

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extension_kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.services.extension_registry_services.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions_service import ExtensionsService
from consortium.server.utils import log_and_propagate_error_on_service_method


# A typed view over the agent profiles in the shared extension registry. The extensions
# service is the only thing that loads and unloads extensions; the load, unload and
# reload methods here are temporary delegates to it.
#
# The agent profiles service is an internal service that is meant to only be
# accessed by the server's internal services, plugins, and event hooks. The external
# forward facing REST API should not have access to this service.
class AgentProfilesService:
    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        agent_profile_kind: AgentProfileKind,
        extensions_service: ExtensionsService,
    ) -> None:
        self._extension_registry = extension_registry
        self._agent_profile_kind = agent_profile_kind
        self._extensions_service = extensions_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Agent Profiles Service"

    def __repr__(self) -> str:
        return "AgentProfilesService()"

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_agent_profile(self, agent_profile: AgentProfile) -> None:
        """Registers and activates an already-instantiated agent profile.

        Before the profile is registered, its agent type is checked: a string
        `agent_type` is resolved to the agent type of the profile it names, which must be
        one of its `extension_dependencies`, and an agent type class is checked for a
        name clash. A profile that fails either check is not registered.

        Args:
            agent_profile: The agent profile instance to load.

        Raises:
            AgentProfileAlreadyRegisteredError: If an agent profile with the same ID
                is already registered in the agent profiles service.
            DuplicateAgentProfileLabelError: If an extension with the same label is
                already loaded.
            DuplicateAgentTypeNameError: If the profile's agent type class has the
                same name as a distinct agent type class of a registered profile. The
                profile is not registered.
            UnresolvableAgentTypeReferenceError: If the profile's `agent_type` is a
                string and no profile in its `extension_dependencies` defines an agent
                type with that name. The profile is not registered.
        """
        await self._extensions_service.load_extension(
            loaded=agent_profile, kind=self._agent_profile_kind
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_agent_profile_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> AgentProfile | None:
        """Loads an agent profile from a directory, registering and activating it.

        Disabled profiles are skipped unless `ignore_enabled_flag` is
        `True`. The profile's agent type is checked before it is registered, as in
        `load_agent_profile`.

        Args:
            directory: Path to the directory
                containing the agent profile project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest. Defaults to `False`.

        Returns:
            The loaded agent profile, or `None` if the profile is
                disabled and the enabled check is not overridden.

        Raises:
            AgentProfileLoadingError: If the profile cannot be found, imported,
                validated or registered (see
                `ExtensionsService.load_extension_from_directory`).
            DuplicateAgentTypeNameError: If the profile's agent type class has the
                same name as a distinct agent type class of a registered profile. The
                profile is not registered.
            UnresolvableAgentTypeReferenceError: If the profile's `agent_type` is a
                string and no profile in its `extension_dependencies` defines an agent
                type with that name. The profile is not registered.
        """
        return await self._extensions_service.load_extension_from_directory(
            directory=directory,
            kind=self._agent_profile_kind,
            ignore_enabled=ignore_enabled_flag,
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def unload_agent_profile_by_agent_profile_id(
        self,
        agent_profile_id: str | uuid.UUID,
    ) -> None:
        """Deactivates and deregisters a loaded agent profile by its ID.

        Args:
            agent_profile_id: The ID of the agent profile to unload.

        Raises:
            AgentProfileNotFoundError: If no agent profile with the given ID is
                registered.
            ExtensionHasDependentsError: If another loaded extension depends on the
                agent profile (a profile that refers to its agent type, for example).
        """
        agent_profile = self.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent_profile_id
        )
        await self._extensions_service.unload_extension(label=agent_profile.label)

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def reload_agent_profile_by_agent_profile_id(
        self,
        agent_profile_id: str | uuid.UUID,
        ignore_enabled_flag: bool = False,
    ) -> AgentProfile | None:
        """Unloads and reloads an agent profile from its original directory.

        The reloaded profile's agent type is checked before it is registered, as in
        `load_agent_profile`. If the profile is disabled after reload and
        `ignore_enabled_flag` is `False`, the profile will only be unloaded, not
        reloaded.

        Args:
            agent_profile_id: The ID of the agent profile to reload.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest during reload. Defaults to `False`.

        Returns:
            The reloaded agent profile instance, or `None` if the profile
                was disabled and the enabled check was not overridden.

        Raises:
            AgentProfileNotFoundError: If no agent profile with the given ID is
                registered.
            ExtensionHasDependentsError: If another loaded extension depends on the
                agent profile (a profile that refers to its agent type, for example).
            AgentProfileLoadingError: If the profile cannot be loaded again (see
                `ExtensionsService.load_extension_from_directory`).
            DuplicateAgentTypeNameError: If the reloaded profile's agent type class
                has the same name as a distinct agent type class of a registered
                profile. The profile is not registered.
            UnresolvableAgentTypeReferenceError: If the reloaded profile's `agent_type`
                is a string and no profile in its `extension_dependencies` defines an
                agent type with that name. The profile is not registered.
        """
        agent_profile = self.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent_profile_id
        )
        return await self._extensions_service.reload_extension(
            label=agent_profile.label, ignore_enabled=ignore_enabled_flag
        )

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
