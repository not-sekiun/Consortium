import uuid

from loguru import logger

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.events_service import EventsService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# A typed view over the event hooks in the shared extension registry, plus what is
# specific to event hooks: the event types and triggering an event. The extensions
# service is the only thing that loads and unloads extensions.
class EventHooksService:
    def __init__(
        self,
        events_service: EventsService,
        extension_registry: ExtensionRegistry,
        event_hook_kind: EventHookKind,
    ) -> None:
        self._events_service = events_service
        self._extension_registry = extension_registry
        self._event_hook_kind = event_hook_kind
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug(f"Started {self}")

    def __str__(self) -> str:
        return "Event Hooks Service"

    def __repr__(self) -> str:
        return "EventHooksService()"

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
                represented in the group as the consortium-level `EventHookTriggerError`,
                and a handler that ends with `asyncio.CancelledError` as an
                `EventHandlerCancelledError`.
            asyncio.CancelledError: If the caller awaiting this method is itself
                cancelled.
        """
        self._logger.debug("Triggered event: {}", event)
        await self._events_service.trigger_event(
            event_type=event.event_type,
            message=event.message,
            data=event.data,
        )
