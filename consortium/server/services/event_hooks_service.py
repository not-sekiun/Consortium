import pathlib
import uuid
from collections.abc import Callable
from typing import TYPE_CHECKING

from loguru import logger

from consortium.api.models.enums import EventType
from consortium.framework._core.framework_exceptions.event_hooks_framework_exceptions import (
    EventHooksFrameworkError,
)
from consortium.framework.event_hooks._event import Event
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    EventHookDiscoveryFileSystemError,
    EventHookLoadingError,
    EventHooksServiceError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.component_loader_services.event_hook_loader_service import (
    EventHookLoaderService,
)
from consortium.server.services.component_registry_services.event_hook_registry_service import (
    EventHookRegistryService,
)
from consortium.server.services.events_service import EventsService
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils import (
    log_and_propagate_error_on_service_method,
    wrap_filesystem_errors,
)

if TYPE_CHECKING:
    from consortium.server.server_services import ComponentServices


class EventHooksService:
    def __init__(
        self,
        events_service: EventsService,
        release_service: ReleaseService,
        paths_service: PathsService,
        get_component_services: Callable[[], ComponentServices],
    ) -> None:
        self._event_hooks_directory = paths_service.event_hooks_directory
        self._events_service = events_service
        self._event_hook_loader_service = EventHookLoaderService(
            release_service=release_service,
            paths_service=paths_service,
            get_component_services=get_component_services,
        )
        self._event_hook_registry_service = EventHookRegistryService(
            component_loader_service=self._event_hook_loader_service,
            component_framework_directory=self._event_hooks_directory,
            events_service=events_service,
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug(f"Started {self}")

    def __str__(self) -> str:
        return "Event Hooks Service"

    def __repr__(self) -> str:
        return "EventHooksService()"

    @log_and_propagate_error_on_service_method
    def get_event_hook_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> BaseEventHook | None:
        """Instantiates an event hook from a directory without registering it.

        Disabled event hooks (as indicated by `enabled: false` in their `manifest.json`)
        are not instantiated unless `ignore_enabled_flag` is `True`.

        Args:
            directory: Path to the directory containing
                the event hook project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the `enabled`
                check in the manifest. Defaults to `False`.

        Returns:
            The instantiated event hook, or `None` if the event hook is disabled and
            the enabled check is not overridden.

        Raises:
            EventHookManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidEventHookManifestFileJSONError: If `manifest.json` contains
                invalid JSON.
            InvalidEventHookManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema.
            InvalidEventHookPyProjectFileTOMLError: If `pyproject.toml` is not
                valid TOML.
            InvalidEventHookPyProjectFileDependencyError: If `pyproject.toml`
                contains an invalid dependency entry.
            EventHookEntryPointModuleNotFoundError: If the entry-point module
                cannot be found.
            EventHookSymbolNotFoundError: If the symbol specified in the manifest
                is not found.
            EventHookInterfaceError: If the class does not inherit from the
                expected base class.
            IncompatibleEventHookFrameworkVersionError: If the event hook is
                incompatible with the current framework version.
            InternalEventHookError: If an unhandled exception occurs while
                loading the event hook.
        """
        event_hook = self._event_hook_registry_service.get_component_from_directory(
            directory=directory,
            ignore_enabled_component_flag=ignore_enabled_flag,
        )
        if event_hook is None:
            self._logger.debug(
                "Skipped retrieving event hook from '{}' because it was disabled."
                "Either enable it in its manifest or force retrieve it by setting the "
                "`ignore_enabled_flag` to `True`.",
                str(directory),
            )
        else:
            self._logger.debug(
                "Retrieved event hook {} from directory: {}",
                repr(event_hook),
                str(directory),
            )
        return event_hook

    @log_and_propagate_error_on_service_method
    def get_all_event_hooks_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> tuple[
        list[BaseEventHook],
        list[pathlib.Path],
        list[tuple[pathlib.Path, EventHookLoadingError]],
    ]:
        """Recursively scans a directory for event hooks and instantiates them.

        Disabled event hooks (as indicated by `enabled: false` in their `manifest.json`)
        are skipped unless `ignore_enabled_flag` is `True`.

        Args:
            directory: The directory to scan for event hooks.
            ignore_enabled_flag: When `True`, bypasses the `enabled`
                check in each event hook's manifest. Defaults to `False`.

        Returns:
            A three-element tuple: (1) a list of successfully instantiated event
            hooks, (2) a list of paths skipped because the event hook was disabled,
            and (3) a list of `(path, error)` tuples for event hooks that failed to
            load.

        Raises:
            EventHookDiscoveryFileSystemError: If the recursive filesystem scan
                of `directory` fails, for example because a subdirectory is
                removed mid-scan or cannot be read due to a permissions error.
                This happens before any individual event hook is loaded, so it is
                not one of the per-event-hook errors collected in the returned
                error list, it propagates to the caller.
        """
        with wrap_filesystem_errors(
            error_type=EventHookDiscoveryFileSystemError,
            operation="recursively scan for event hooks",
            path=directory,
        ):
            retrieved, skipped, errored = (
                self._event_hook_registry_service.get_all_components_from_directory(
                    directory=directory,
                    ignore_enabled_component_flag=ignore_enabled_flag,
                )
            )
        self._logger.debug(
            "Retrieved event hooks from '{}' ({} event hook(s) retrieved, {} event hook(s) "
            "skipped, {} event hook(s) failed to load)",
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
    def register_event_hook(self, event_hook: BaseEventHook) -> BaseEventHook:
        """Registers an already-instantiated event hook with the service.

        Args:
            event_hook: The event hook instance to register.

        Returns:
            The registered event hook instance.

        Raises:
            EventHookAlreadyRegisteredError: If an event hook with the same ID is
                already registered.
            DuplicateEventHookLabelError: If an event hook with the same label is
                already registered.
            ComponentDependencyNotFoundError: If the event hook declares a dependency
                on another component that is not registered.
            IncompatibleComponentDependencyVersionError: If the event hook declares a
                dependency on a registered component whose version does not satisfy
                the required specifier.
        """
        self._event_hook_registry_service.register_component(
            component=event_hook,
        )
        self._logger.debug("Registered event hook: {!r}", event_hook)
        return event_hook

    @log_and_propagate_error_on_service_method
    def register_event_hook_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> BaseEventHook | None:
        """Instantiates and registers an event hook from a directory.

        Disabled event hooks are skipped unless `ignore_enabled_flag` is
        `True`.

        Args:
            directory: Path to the directory containing
                the event hook project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the `enabled`
                check in the manifest. Defaults to `False`.

        Returns:
            The registered event hook instance, or `None` if the
                event hook is disabled and the enabled check is not overridden.

        Raises:
            EventHookManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidEventHookManifestFileJSONError: If `manifest.json` contains
                invalid JSON.
            InvalidEventHookManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema.
            InvalidEventHookPyProjectFileTOMLError: If `pyproject.toml` is not
                valid TOML.
            InvalidEventHookPyProjectFileDependencyError: If `pyproject.toml`
                contains an invalid dependency entry.
            EventHookEntryPointModuleNotFoundError: If the entry-point module
                cannot be found.
            EventHookSymbolNotFoundError: If the symbol specified in the manifest
                is not found.
            EventHookInterfaceError: If the class does not inherit from the
                expected base class.
            IncompatibleEventHookFrameworkVersionError: If the event hook is
                incompatible with the current framework version.
            InternalEventHookError: If an unhandled exception occurs while
                loading the event hook.
            EventHookAlreadyRegisteredError: If an event hook with the same ID is
                already registered.
            DuplicateEventHookLabelError: If an event hook with the same label is
                already registered.
            ComponentDependencyNotFoundError: If the event hook declares a dependency
                on another component that is not registered.
            IncompatibleComponentDependencyVersionError: If the event hook declares a
                dependency on a registered component whose version does not satisfy
                the required specifier.
        """
        event_hook = (
            self._event_hook_registry_service.register_component_from_directory(
                directory=directory,
                ignore_enabled_component_flag=ignore_enabled_flag,
            )
        )
        if event_hook is None:
            self._logger.warning(
                "Skipped registering event hook from '{}' because it was disabled. Either "
                "enable it in its manifest or force register it by setting the "
                "`ignore_enabled_flag` to `True`.",
                str(directory),
            )
        else:
            self._logger.info("Registered event hook: {}", event_hook)
            self._logger.debug("Registered event hook: {!r}", event_hook)
        return event_hook

    @log_and_propagate_error_on_service_method
    async def load_event_hook(self, event_hook: BaseEventHook) -> BaseEventHook:
        """Registers and activates an already-instantiated event hook.

        Args:
            event_hook: The event hook instance to load.

        Returns:
            The loaded event hook instance.

        Raises:
            EventHookAlreadyRegisteredError: If an event hook with the same ID is
                already registered.
            DuplicateEventHookLabelError: If an event hook with the same label is
                already registered.
            ComponentDependencyNotFoundError: If the event hook declares a dependency
                on another component that is not registered.
            IncompatibleComponentDependencyVersionError: If the event hook declares a
                dependency on a registered component whose version does not satisfy
                the required specifier.
            EventHookSetupError: If an error occurs while the event hook is setting
                up.
        """
        event_hook = await self._event_hook_registry_service.load_component(
            component=event_hook,
        )
        self._logger.debug("Loaded event hook: {!r}", event_hook)
        return event_hook

    @log_and_propagate_error_on_service_method
    async def load_event_hook_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_flag: bool = False,
    ) -> BaseEventHook | None:
        """Instantiates, registers, and activates an event hook from a directory.

        Disabled event hooks are skipped unless `ignore_enabled_flag` is
        `True`.

        Args:
            directory: Path to the directory containing
                the event hook project files and `manifest.json`.
            ignore_enabled_flag: When `True`, bypasses the `enabled`
                check in the manifest. Defaults to `False`.

        Returns:
            The loaded event hook instance, or `None` if the event hook is disabled and
            the enabled check is not overridden.

        Raises:
            EventHookManifestFileNotFoundError: If `manifest.json` is missing.
            InvalidEventHookManifestFileJSONError: If `manifest.json` contains
                invalid JSON.
            InvalidEventHookManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema.
            EventHookEntryPointModuleNotFoundError: If the entry-point module
                cannot be found.
            EventHookSymbolNotFoundError: If the symbol specified in the manifest
                is not found.
            EventHookInterfaceError: If the class does not inherit from the
                expected base class.
            IncompatibleEventHookFrameworkVersionError: If the event hook is
                incompatible with the current framework version.
            InternalEventHookError: If an unhandled exception occurs while
                loading the event hook.
            EventHookAlreadyRegisteredError: If an event hook with the same ID is
                already registered.
            DuplicateEventHookLabelError: If an event hook with the same label is
                already registered.
            ComponentDependencyNotFoundError: If the event hook declares a dependency
                on another component that is not registered.
            IncompatibleComponentDependencyVersionError: If the event hook declares a
                dependency on a registered component whose version does not satisfy
                the required specifier.
            EventHookSetupError: If an error occurs while the event hook is setting
                up.
        """
        event_hook = (
            await self._event_hook_registry_service.load_component_from_directory(
                directory=directory,
                ignore_enabled_component_flag=ignore_enabled_flag,
            )
        )
        if event_hook is None:
            self._logger.warning(
                "Skipped loading event hook from '{}' because it was disabled. Either "
                "enable it in its manifest or force load it by setting the "
                "`ignore_enabled_flag` to `True`.",
                str(directory),
            )
        else:
            self._logger.info("Loaded event hook: {}", event_hook)
            self._logger.debug("Loaded event hook: {!r}", event_hook)
        return event_hook

    @log_and_propagate_error_on_service_method
    async def unload_event_hook_by_event_hook_id(
        self,
        event_hook_id: str | uuid.UUID,
    ) -> None:
        """Deactivates and deregisters a loaded event hook by its ID.

        Args:
            event_hook_id: The ID of the event hook to unload.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
            EventHookTeardownError: If an error occurs while the event hook is
                tearing down.
        """
        event_hook = (
            await self._event_hook_registry_service.unload_component_by_component_id(
                component_id=event_hook_id,
            )
        )
        self._logger.info("Unloaded event hook: {}", event_hook)
        self._logger.debug("Unloaded event hook: {!r}", event_hook)

    @log_and_propagate_error_on_service_method
    async def reload_event_hook_by_event_hook_id(
        self,
        event_hook_id: str | uuid.UUID,
        ignore_enabled_flag: bool = False,
    ) -> BaseEventHook | None:
        """Unloads and reloads an event hook from its original directory.

        If the event hook is disabled after reload and `ignore_enabled_flag`
        is `False`, the event hook will only be unloaded, not reloaded.

        Args:
            event_hook_id: The ID of the event hook to reload.
            ignore_enabled_flag: When `True`, bypasses the `enabled` check
                in the manifest during reload. Defaults to `False`.

        Returns:
            The reloaded event hook instance, or `None` if the event hook was disabled
            and the enabled check was not overridden.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
            EventHookTeardownError: If an error occurs while the previously loaded
                event hook is tearing down.
            EventHookManifestFileNotFoundError: If `manifest.json` is missing from
                the event hook's directory on reload.
            InvalidEventHookManifestFileJSONError: If `manifest.json` contains
                invalid JSON on reload.
            InvalidEventHookManifestFileSchemaError: If `manifest.json` does not
                follow the expected schema on reload.
            EventHookEntryPointModuleNotFoundError: If the entry-point module
                cannot be found on reload.
            EventHookSymbolNotFoundError: If the symbol specified in the manifest
                is not found on reload.
            EventHookInterfaceError: If the class does not inherit from the
                expected base class on reload.
            IncompatibleEventHookFrameworkVersionError: If the event hook is
                incompatible with the current framework version on reload.
            InternalEventHookError: If an unhandled exception occurs while
                reloading the event hook.
            EventHookAlreadyRegisteredError: If the reloaded event hook's ID is
                already registered.
            DuplicateEventHookLabelError: If the reloaded event hook's label is
                already registered.
            ComponentDependencyNotFoundError: If the reloaded event hook declares a
                dependency on another component that is not registered.
            IncompatibleComponentDependencyVersionError: If the reloaded event hook
                declares a dependency on a registered component whose version does
                not satisfy the required specifier.
            EventHookSetupError: If an error occurs while the reloaded event hook
                is setting up.
        """
        event_hook = (
            await self._event_hook_registry_service.reload_component_by_component_id(
                component_id=event_hook_id,
                ignore_enabled_component_flag=ignore_enabled_flag,
            )
        )
        if event_hook is None:
            self._logger.warning(
                "Previously loaded event hook with ID '{}' could not be reloaded "
                "because it is currently disabled. As a result, the event hook has "
                "only been unloaded but not loaded back. Either enable it in its "
                "manifest and load it again or force load it by setting the "
                "`ignore_enabled_flag` to `True`.",
                event_hook_id,
            )
        else:
            self._logger.info("Reloaded event hook: {}", event_hook)
            self._logger.debug("Reloaded event hook: {!r}", event_hook)
        return event_hook

    @log_and_propagate_error_on_service_method
    async def load_framework_event_hooks(
        self,
        ignore_enabled_flag: bool = False,
    ) -> None:
        """Scans the framework's event hooks directory and loads all enabled event hooks.

        Disabled event hooks and those that fail to load are logged and skipped without
        aborting the overall load.

        Args:
            ignore_enabled_flag: When `True`, bypasses the `enabled`
                check in each event hook's manifest. Defaults to `False`.

        Raises:
            EventHookDiscoveryFileSystemError: If the framework event hooks
                directory cannot be scanned (for example, due to a permissions
                error) while discovering candidate event hook directories.
        """
        self._logger.info("Loading framework event hooks...")
        retrieved, skipped, errored = self.get_all_event_hooks_from_directory(
            directory=self._event_hooks_directory,
            ignore_enabled_flag=ignore_enabled_flag,
        )
        for path in skipped:
            self._logger.info(
                "- Skipped loading plugin from '{}' because it was disabled",
                str(path),
            )
        if errored:
            for _, error in errored:
                self._logger.error(
                    "- {}",
                    str(error),
                )

        # TODO: Build in topological sorting after figuring out how to implement the
        #  dependency system?
        failed_to_load = 0
        for event_hook in retrieved:
            try:
                await self.load_event_hook(event_hook=event_hook)
                self._logger.success("- Loaded event hook: {}", event_hook)
                self._logger.debug("- Loaded event hook: {!r}", event_hook)
            except (EventHooksFrameworkError, EventHooksServiceError) as exc:
                failed_to_load += 1
                self._logger.error("- {}", exc)

        self._logger.info(
            "Loaded event hooks from '{}' ({} event hook(s) loaded, {} event "
            "hook(s) skipped, {} event hook(s) failed to load)",
            str(self._event_hooks_directory),
            len(retrieved) - failed_to_load,
            len(skipped),
            len(errored) + failed_to_load,
        )

    @log_and_propagate_error_on_service_method
    async def unload_framework_event_hooks(self) -> None:
        """Unloads all event hooks that were loaded from the framework's event hooks directory.

        Raises:
            EventHookNotFoundError: If an event hook selected for unloading is no
                longer registered by the time its unload is attempted.
            EventHookTeardownError: If an error occurs while an event hook is
                tearing down.
        """
        self._logger.info("Unloading framework event hooks...")
        unloaded_event_hooks = 0
        for event_hook in self.get_all_event_hooks():
            if event_hook.root_directory.resolve().is_relative_to(
                self._event_hooks_directory.resolve()
            ):
                await self.unload_event_hook_by_event_hook_id(
                    event_hook_id=str(event_hook.event_hook_id),
                )
                unloaded_event_hooks += 1

        self._logger.info(
            "Unloaded framework event hooks ({} event hook(s) unloaded)",
            unloaded_event_hooks,
        )

    @log_and_propagate_error_on_service_method
    async def reload_framework_event_hooks(
        self,
    ) -> None:
        """Unloads all framework event hooks then reloads them from the event hooks directory.

        Per-event-hook load failures during the load half are caught and logged rather
        than propagated, so a single bad event hook does not abort loading the rest.

        Raises:
            EventHookNotFoundError: If an event hook selected for unloading is no
                longer registered by the time its unload is attempted, during the
                unload half.
            EventHookTeardownError: If an error occurs while an event hook is
                tearing down, during the unload half.
            EventHookDiscoveryFileSystemError: If the framework event hooks
                directory cannot be scanned during the load half.
        """
        self._logger.info("Reloading framework event hooks...")
        await self.unload_framework_event_hooks()
        await self.load_framework_event_hooks()
        self._logger.info("Reloaded framework event hooks")

    @log_and_propagate_error_on_service_method
    def get_event_hook_by_event_hook_id(
        self, event_hook_id: str | uuid.UUID
    ) -> BaseEventHook:
        """Returns a loaded event hook by its ID.

        Args:
            event_hook_id: The ID of the event hook to retrieve.

        Returns:
            The requested event hook.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
        """
        event_hook = self._event_hook_registry_service.get_component_by_component_id(
            component_id=event_hook_id,
        )
        self._logger.debug(f"Retrieved event hook: {event_hook!r}")
        return event_hook

    @log_and_propagate_error_on_service_method
    def get_all_event_hooks(self) -> list[BaseEventHook]:
        """Returns all currently loaded event hooks.

        Returns:
            A list of all loaded event hooks. Empty if none are
                loaded.
        """
        event_hooks = self._event_hook_registry_service.get_all_components()
        self._logger.debug(
            "Retrieved all event hooks ({} event hook(s) retrieved)",
            len(event_hooks),
        )
        return event_hooks

    @log_and_propagate_error_on_service_method
    def get_all_event_types(self) -> list[EventType]:
        """Returns all supported event types.

        Returns:
            A list of all values from the `EventType` enum.
        """
        event_types = list(EventType)
        self._logger.debug(
            "Retrieved all event types ({} event type(s) retrieved)",
            event_types,
        )
        return event_types

    @log_and_propagate_error_on_service_method
    async def trigger_event(self, event: Event) -> None:
        """Triggers an event, invoking every handler registered for its type.

        This is a convenience wrapper around `EventsService.trigger_event` for callers
        already working with the event hooks service. It delegates entirely to the
        events service so event hooks and any other registered handlers (for example,
        websocket subscribers) are notified through the same code path.

        Args:
            event: The event to trigger.

        Raises:
            ExceptionGroup: If one or more registered handlers raise exceptions. Event
                hooks that raise `EventHookTriggerError` from `on_triggered()` are
                represented in the group as the consortium-level `EventHookTriggerError`.
        """
        self._logger.debug("Triggered event: {}", event)
        await self._events_service.trigger_event(
            event_type=event.event_type,
            message=event.message,
            data=event.data,
        )
