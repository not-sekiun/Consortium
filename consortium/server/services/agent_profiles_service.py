import graphlib
import pathlib
import uuid

from loguru import logger

from consortium.framework._core.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplatesFrameworkError,
)
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileDiscoveryFileSystemError,
    AgentProfileLoadingError,
    AgentProfilesServiceError,
)
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    C2TypesServiceError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.c2_types_service import C2TypesService
from consortium.server.services.extension_registry_services.agent_profile_registry_service import (
    AgentProfileRegistryService,
)
from consortium.server.services.paths_service import PathsService
from consortium.server.utils import (
    log_and_propagate_error_on_service_method,
    normalize_uuid,
    wrap_filesystem_errors,
)


# The agent profiles service is an internal service that is meant to only be
# accessed by the server's internal services, plugins, and event hooks. The external
# forward facing REST API should not have access to this service.
class AgentProfilesService:
    def __init__(
        self,
        paths_service: PathsService,
        agent_profile_registry_service: AgentProfileRegistryService,
        c2_types_service: C2TypesService,
    ) -> None:
        self._agents_directory = paths_service.agents_directory
        self._agent_profile_registry_service = agent_profile_registry_service
        self._c2_types_service = c2_types_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Agent Profiles Service"

    def __repr__(self) -> str:
        return "AgentProfilesService()"

    @log_and_propagate_error_on_service_method
    def get_agent_profile_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> AgentProfile | None:
        """Instantiates an agent profile from a directory without registering it.

        Disabled agent profiles (as indicated by `enabled: false` in their
        `manifest.json`) are not instantiated unless `ignore_enabled_flag`
        is `True`.

        Args:
            directory: Path to the directory
                containing the agent profile project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest. Defaults to `False`.

        Returns:
            The instantiated agent profile, or `None` if the
                profile is disabled and the enabled check is not overridden.

        Raises:
            AgentProfileManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidAgentProfileManifestFileJSONError: If `manifest.json` contains
                invalid JSON.
            InvalidAgentProfileManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema.
            InvalidAgentProfilePyProjectFileTOMLError: If `pyproject.toml` is not
                valid TOML.
            InvalidAgentProfilePyProjectFileDependencyError: If `pyproject.toml`
                contains an invalid dependency entry.
            AgentProfileEntryPointModuleNotFoundError: If the entry-point module
                specified in the manifest cannot be found.
            AgentProfileSymbolNotFoundError: If the symbol specified in the manifest
                is not found in the entry-point module.
            AgentProfileInterfaceError: If the agent profile class does not
                correctly inherit from the expected base class.
            IncompatibleAgentProfileFrameworkVersionError: If the profile is
                incompatible with the current framework version.
            InternalAgentProfileError: If an unhandled exception occurs while
                loading the profile.
        """
        agent_profile = (
            self._agent_profile_registry_service.get_extension_from_directory(
                directory=directory,
                ignore_enabled_extension_flag=ignore_enabled_flag,
            )
        )
        if agent_profile is None:
            self._logger.debug(
                "Skipped loading agent profile from '{}' because it was disabled",
                str(directory),
            )
        else:
            self._logger.debug(
                "Retrieved agent profile {} from directory: {}",
                repr(agent_profile),
                str(directory),
            )
        return agent_profile

    @log_and_propagate_error_on_service_method
    def get_all_agent_profiles_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> tuple[
        list[AgentProfile],
        list[pathlib.Path],
        list[tuple[pathlib.Path, AgentProfileLoadingError]],
    ]:
        """Recursively scans a directory for agent profiles and instantiates them.

        Args:
            directory: The directory to scan for agent profiles.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in each profile's manifest. Defaults to `False`.

        Returns:
            A three-element tuple: (1) a list of successfully instantiated agent
            profiles, (2) a list of paths skipped because the profile was disabled,
            and (3) a list of `(path, error)` tuples for profiles that failed to
            load.

        Raises:
            AgentProfileDiscoveryFileSystemError: If the recursive filesystem scan
                of `directory` fails, for example because a subdirectory is
                removed mid-scan or cannot be read due to a permissions error.
                This happens before any individual agent profile is loaded, so it
                is not one of the per-profile errors collected in the returned
                error list, it propagates to the caller.
        """
        with wrap_filesystem_errors(
            error_type=AgentProfileDiscoveryFileSystemError,
            operation="recursively scan for agent profiles",
            path=directory,
        ):
            retrieved, skipped, errored = (
                self._agent_profile_registry_service.get_all_extensions_from_directory(
                    directory=directory,
                    ignore_enabled_extension_flag=ignore_enabled_flag,
                )
            )
        self._logger.debug(
            "Retrieved agent profiles from '{}' ({} agent profile(s) retrieved, "
            "{} agent profile(s) skipped, {} agent profile(s) failed to load)",
            directory,
            len(retrieved),
            len(skipped),
            len(errored),
        )
        return (
            retrieved,
            skipped,
            errored,
        )

    @log_and_propagate_error_on_service_method
    async def load_agent_profile(self, agent_profile: AgentProfile) -> None:
        """Registers and activates an already-instantiated agent profile.

        Before the profile is registered, its agent type is checked: a string
        `agent_type` is resolved to the agent type of the profile it names, which must be
        one of its `extension_dependencies`, and an agent type class is checked for a
        name clash. A profile that fails either check is not registered. After loading,
        the compatible agent type index for listener profiles is updated.

        Args:
            agent_profile: The agent profile instance to load.

        Raises:
            AgentProfileAlreadyRegisteredError: If an agent profile with the same ID
                is already registered in the agent profiles service.
            DuplicateAgentTypeNameError: If the profile's agent type class has the
                same name as a distinct agent type class of a registered profile. The
                profile is not registered.
            UnresolvableAgentTypeReferenceError: If the profile's `agent_type` is a
                string and no profile in its `extension_dependencies` defines an agent
                type with that name. The profile is not registered.
        """
        agent_profile = await self._agent_profile_registry_service.load_extension(
            extension=agent_profile,
        )
        self._c2_types_service._resolve_registered_compatible_agent_types_for_listener_profiles()
        self._logger.debug("Loaded agent profile: {}", agent_profile)

    @log_and_propagate_error_on_service_method
    async def load_agent_profile_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> AgentProfile | None:
        """Loads an agent profile from a directory, registering and activating it.

        Disabled profiles are skipped unless `ignore_enabled_flag` is
        `True`. The profile's agent type is checked before it is registered, as in
        `load_agent_profile`. After a successful load, the compatible agent type index
        for listener profiles is updated.

        Args:
            directory: Path to the directory
                containing the agent profile project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in the manifest. Defaults to `False`.

        Returns:
            The loaded agent profile, or `None` if the profile is
                disabled and the enabled check is not overridden.

        Raises:
            AgentProfileManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidAgentProfileManifestFileJSONError: If `manifest.json` contains
                invalid JSON.
            InvalidAgentProfileManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema.
            AgentProfileEntryPointModuleNotFoundError: If the entry-point module
                cannot be found.
            AgentProfileSymbolNotFoundError: If the symbol specified in the manifest
                is not found.
            AgentProfileInterfaceError: If the class does not inherit from the
                expected base class.
            IncompatibleAgentProfileFrameworkVersionError: If the profile is
                incompatible with the current framework version.
            InternalAgentProfileError: If an unhandled exception occurs while
                loading the profile.
            AgentProfileAlreadyRegisteredError: If an agent profile with the same ID
                is already registered in the agent profiles service.
            DuplicateAgentTypeNameError: If the profile's agent type class has the
                same name as a distinct agent type class of a registered profile. The
                profile is not registered.
            UnresolvableAgentTypeReferenceError: If the profile's `agent_type` is a
                string and no profile in its `extension_dependencies` defines an agent
                type with that name. The profile is not registered.
        """
        agent_profile = (
            await self._agent_profile_registry_service.load_extension_from_directory(
                directory=directory,
                ignore_enabled_extension_flag=ignore_enabled_flag,
            )
        )
        if agent_profile is None:
            self._logger.warning(
                "Agent profile could not be loaded from {} because it is "
                "currently disabled. Either enable it in its manifest or force "
                "load it by setting the `ignore_enabled_flag` to "
                "`True`.",
                str(directory),
            )
        else:
            self._c2_types_service._resolve_registered_compatible_agent_types_for_listener_profiles()
        self._logger.debug("Loaded agent profile: {}", agent_profile)
        return agent_profile

    @log_and_propagate_error_on_service_method
    async def unload_agent_profile_by_agent_profile_id(
        self,
        agent_profile_id: str | uuid.UUID,
    ) -> None:
        """Deactivates and deregisters a loaded agent profile by its ID.

        After unloading, the compatible agent type index for listener profiles is
        updated to reflect the removal.

        Args:
            agent_profile_id: The ID of the agent profile to unload.

        Raises:
            AgentProfileNotFoundError: If no agent profile with the given ID is
                registered.
        """
        agent_profile = await (
            self._agent_profile_registry_service.unload_extension_by_extension_id(
                extension_id=agent_profile_id,
            )
        )
        self._c2_types_service._resolve_registered_compatible_agent_types_for_listener_profiles()
        self._logger.info("Unloaded agent profile: {}", agent_profile)
        self._logger.debug("Unloaded agent profile: {!r}", agent_profile)

    @log_and_propagate_error_on_service_method
    async def reload_agent_profile_by_agent_profile_id(
        self,
        agent_profile_id: str | uuid.UUID,
        ignore_enabled_flag: bool = False,
    ) -> AgentProfile | None:
        """Unloads and reloads an agent profile from its original directory.

        The reloaded profile's agent type is checked before it is registered, as in
        `load_agent_profile`. After a successful reload, the compatible agent type index
        for listener profiles is updated. If the profile is disabled after reload
        and `ignore_enabled_flag` is `False`, the profile will only be
        unloaded, not reloaded.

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
            AgentProfileManifestFileNotFoundError: If `manifest.json` is missing from
                the profile's directory at the time of reload.
            InvalidAgentProfileManifestFileJSONError: If `manifest.json` contains
                invalid JSON at the time of reload.
            InvalidAgentProfileManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema at the time of reload.
            AgentProfileEntryPointModuleNotFoundError: If the entry-point module
                specified in the manifest cannot be found at the time of reload.
            AgentProfileSymbolNotFoundError: If the symbol specified in the manifest
                is not found at the time of reload.
            AgentProfileInterfaceError: If the class does not inherit from the
                expected base class at the time of reload.
            IncompatibleAgentProfileFrameworkVersionError: If the profile is
                incompatible with the current framework version at the time of
                reload.
            InternalAgentProfileError: If an unhandled exception occurs while
                reloading the profile.
            AgentProfileAlreadyRegisteredError: If an agent profile with the same ID
                is already registered in the agent profiles service.
            DuplicateAgentTypeNameError: If the profile's agent type class has the
                same name as a distinct agent type class of a registered profile. The
                profile is not registered.
            UnresolvableAgentTypeReferenceError: If the profile's `agent_type` is a
                string and no profile in its `extension_dependencies` defines an agent
                type with that name. The profile is not registered.
        """
        agent_profile = await (
            self._agent_profile_registry_service.reload_extension_by_extension_id(
                extension_id=agent_profile_id,
                ignore_enabled_extension_flag=ignore_enabled_flag,
            )
        )
        if agent_profile is None:
            self._logger.warning(
                "Agent profile with ID '{}' could not be reloaded because it is "
                "currently disabled. Either enable it in its manifest or force "
                "reload it by setting the `ignore_enabled_flag` to "
                "`True`.",
                agent_profile_id,
            )
        else:
            self._c2_types_service._resolve_registered_compatible_agent_types_for_listener_profiles()
        self._logger.info("Reloaded agent profile: {}", agent_profile)
        self._logger.debug("Reloaded agent profile: {!r}", agent_profile)
        return agent_profile

    @log_and_propagate_error_on_service_method
    async def load_framework_agent_profiles(
        self,
        ignore_enabled_flag: bool = False,
    ) -> None:
        """Scans the framework's agent profiles directory and loads all enabled profiles.

        Profiles are loaded in dependency order, so a profile that names another
        profile's agent type loads after it. Disabled profiles, profiles with missing or
        incompatible `extension_dependencies`, and profiles that fail to load are logged
        and skipped without aborting the overall load. A cycle in the dependency graph
        is logged and aborts the load, so no profile is loaded.

        Args:
            ignore_enabled_flag: When `True`, bypasses the
                `enabled` check in each profile's manifest. Defaults to `False`.

        Raises:
            AgentProfileDiscoveryFileSystemError: If the framework agent profiles
                directory cannot be scanned (for example, due to a permissions
                error) while discovering candidate agent profile directories.
        """
        self._logger.info("Loading framework agent profiles...")
        retrieved, skipped, errored = self.get_all_agent_profiles_from_directory(
            directory=self._agents_directory,
            ignore_enabled_flag=ignore_enabled_flag,
        )
        for path in skipped:
            self._logger.info(
                "- Skipped loading agent profile from '{}' because it was disabled",
                str(path),
            )
        if errored:
            for _, error in errored:
                self._logger.error(
                    "- {}",
                    str(error),
                )

        try:
            ordered_agent_profiles, unresolved_agent_profiles = (
                self._agent_profile_registry_service.resolve_extension_load_order(
                    extensions=retrieved,
                )
            )
        except graphlib.CycleError as exc:
            self._logger.error(
                "Unable to load framework agent profiles. Detected circular "
                "dependencies in the agent profile dependency graph: {}. Either remove "
                "the circularly dependent agent profile(s) or fix their dependencies to "
                "resolve the issue.",
                " -> ".join(exc.args[1]),
            )
            return
        for _, error in unresolved_agent_profiles:
            self._logger.error("- {}", error)

        failed_to_load = 0
        for agent_profile in ordered_agent_profiles:
            try:
                await self.load_agent_profile(agent_profile=agent_profile)
                self._logger.success("- Loaded agent profile: {}", agent_profile)
                self._logger.debug("- Loaded agent profile: {!r}", agent_profile)
            except (
                AgentTemplatesFrameworkError,
                AgentProfilesServiceError,
                C2TypesServiceError,
            ) as exc:
                # A refused profile is never registered, so the rest can still load.
                failed_to_load += 1
                self._logger.error("- {}", exc)

        self._logger.info(
            "Loaded agent profiles from '{}' ({} agent profile(s) loaded, "
            "{} agent profile(s) skipped, {} agent profile(s) failed to load)",
            str(self._agents_directory),
            len(ordered_agent_profiles) - failed_to_load,
            len(skipped),
            len(errored) + len(unresolved_agent_profiles) + failed_to_load,
        )

    @log_and_propagate_error_on_service_method
    async def unload_framework_agent_profiles(self) -> None:
        """Unloads all agent profiles that were loaded from the framework's profiles directory.

        Raises:
            AgentProfileNotFoundError: If an agent profile is deregistered between
                being listed and being unloaded.
        """
        self._logger.info("Unloading framework agent profiles...")
        unloaded_agent_profiles = 0
        for agent_profile in self.get_all_agent_profiles():
            if agent_profile.root_directory.resolve().is_relative_to(
                self._agents_directory.resolve()
            ):
                await self.unload_agent_profile_by_agent_profile_id(
                    agent_profile_id=str(agent_profile.agent_profile_id),
                )
                unloaded_agent_profiles += 1
        self._logger.info(
            "Unloaded framework agent profiles ({} agent profile(s) unloaded)",
            unloaded_agent_profiles,
        )

    @log_and_propagate_error_on_service_method
    async def reload_framework_agent_profiles(self) -> None:
        """Unloads all framework agent profiles then reloads them from the profiles directory.

        Raises:
            AgentProfileNotFoundError: If an agent profile is deregistered between
                being listed and being unloaded, during the unload half.
            AgentProfileDiscoveryFileSystemError: If the framework agent profiles
                directory cannot be scanned during the load half.
        """
        self._logger.info("Reloading framework agent profiles...")
        await self.unload_framework_agent_profiles()
        await self.load_framework_agent_profiles()
        self._logger.info("Reloaded framework agent profiles")

    @log_and_propagate_error_on_service_method
    def get_all_agent_profiles(self) -> list[AgentProfile]:
        """Returns all currently loaded agent profiles.

        Returns:
            A list of all loaded agent profiles. Empty if none are
                loaded.
        """
        agent_profiles = self._agent_profile_registry_service.get_all_extensions()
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
        agent_profile_id = normalize_uuid(agent_profile_id)

        agent_profile = (
            self._agent_profile_registry_service.get_extension_by_extension_id(
                extension_id=agent_profile_id,
            )
        )
        self._logger.debug("Retrieved agent profile: {!r}", agent_profile)
        return agent_profile
