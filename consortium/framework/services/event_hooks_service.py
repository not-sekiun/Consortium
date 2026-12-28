import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import EventType

if TYPE_CHECKING:
    from consortium.framework.event_hooks._event import Event
    from consortium.framework.event_hooks.base_event_hook import BaseEventHook


class EventHooksServiceProtocol(Protocol):
    """Gives access to the loaded event hooks."""

    @abstractmethod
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

    @abstractmethod
    def get_all_event_hooks(self) -> list[BaseEventHook]:
        """Returns all currently loaded event hooks.

        Returns:
            A list of all loaded event hooks. Empty if none are
                loaded.
        """

    @abstractmethod
    def get_all_event_types(self) -> list[EventType]:
        """Returns all supported event types.

        Returns:
            A list of all values from the `EventType` enum.
        """

    @abstractmethod
    async def trigger_event(self, event: Event) -> None:
        """Triggers an event, invoking every handler registered for its type.

        This is a convenience wrapper around `events_service.trigger_event` for callers
        already working with the event hooks service. It delegates entirely to the
        events service so event hooks and any other registered handlers (for example,
        websocket subscribers) are notified through the same code path.

        Args:
            event: The event to trigger.

        Raises:
            ExceptionGroup: If one or more registered handlers raise exceptions. Event
                hooks that raise `EventHookTriggerError` from `on_triggered()` are
                represented in the group as the `EventHookTriggerError` of
                `event_hooks_service_exceptions`, and a handler that ends with
                `asyncio.CancelledError` as an `EventHandlerCancelledError`.
            asyncio.CancelledError: If the caller awaiting this method is itself
                cancelled.
        """
