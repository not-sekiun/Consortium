import pathlib
import uuid

from loguru import logger

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.events_service import EventsService
from consortium.server.services.extension_kinds.event_hook_kind import EventHookKind
from consortium.server.services.extension_registry_services.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions_service import ExtensionsService
from consortium.server.utils import log_and_propagate_error_on_service_method


# A typed view over the event hooks in the shared extension registry, plus what is
# specific to event hooks: the event types and triggering an event. The extensions
# service is the only thing that loads and unloads extensions; the load, unload and
# reload methods here are temporary delegates to it.
class EventHooksService:
    def __init__(
        self,
        events_service: EventsService,
        extension_registry: ExtensionRegistry,
        event_hook_kind: EventHookKind,
        extensions_service: ExtensionsService,
    ) -> None:
        self._events_service = events_service
        self._extension_registry = extension_registry
        self._event_hook_kind = event_hook_kind
        self._extensions_service = extensions_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug(f"Started {self}")

    def __str__(self) -> str:
        return "Event Hooks Service"

    def __repr__(self) -> str:
        return "EventHooksService()"

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def load_event_hook(self, event_hook: BaseEventHook) -> BaseEventHook:
        """Registers and activates an already-instantiated event hook.

        Args:
            event_hook: The event hook instance to load.

        Returns:
            The loaded event hook instance.

        Raises:
            EventHookAlreadyRegisteredError: If an event hook with the same ID is
                already registered.
            DuplicateEventHookLabelError: If an extension with the same label is
                already loaded.
            ExtensionDependencyNotFoundError: If the event hook declares a dependency
                on another extension that is not registered.
            IncompatibleExtensionDependencyVersionError: If the event hook declares a
                dependency on a registered extension whose version does not satisfy
                the required specifier.
            EventHookSetupError: If an error occurs while the event hook is setting
                up.
        """
        return await self._extensions_service.load_extension(
            loaded=event_hook, kind=self._event_hook_kind
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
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
            EventHookLoadingError: If the event hook cannot be found, imported,
                validated or registered (see
                `ExtensionsService.load_extension_from_directory`).
            EventHookSetupError: If an error occurs while the event hook is setting
                up.
        """
        return await self._extensions_service.load_extension_from_directory(
            directory=directory,
            kind=self._event_hook_kind,
            ignore_enabled=ignore_enabled_flag,
        )

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
    async def unload_event_hook_by_event_hook_id(
        self,
        event_hook_id: str | uuid.UUID,
    ) -> None:
        """Deactivates and deregisters a loaded event hook by its ID.

        Args:
            event_hook_id: The ID of the event hook to unload.

        Raises:
            EventHookNotFoundError: If no event hook with the given ID is registered.
            ExtensionHasDependentsError: If another loaded extension depends on the
                event hook.
            EventHookTeardownError: If an error occurs while the event hook is
                tearing down.
        """
        event_hook = self.get_event_hook_by_event_hook_id(event_hook_id=event_hook_id)
        await self._extensions_service.unload_extension(label=event_hook.label)

    # Temporary delegate (P3-alt commit 3): removed in commit 4.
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
            ExtensionHasDependentsError: If another loaded extension depends on the
                event hook.
            EventHookTeardownError: If an error occurs while the previously loaded
                event hook is tearing down.
            EventHookLoadingError: If the event hook cannot be loaded again (see
                `ExtensionsService.load_extension_from_directory`).
            EventHookSetupError: If an error occurs while the reloaded event hook
                is setting up.
        """
        event_hook = self.get_event_hook_by_event_hook_id(event_hook_id=event_hook_id)
        return await self._extensions_service.reload_extension(
            label=event_hook.label, ignore_enabled=ignore_enabled_flag
        )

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
        event_hook = self._extension_registry.get_extension_by_id(
            self._event_hook_kind, event_hook_id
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
        event_hooks = self._extension_registry.get_extensions(self._event_hook_kind)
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
