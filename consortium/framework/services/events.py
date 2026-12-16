from abc import abstractmethod
from collections.abc import Awaitable, Callable
from typing import Protocol

from consortium.api.models.enums import EventType
from consortium.framework.event_hooks._event import Event

EventHandler = Callable[[Event], Awaitable[None] | None]
"""A function called with each [`Event`][consortium.framework.services.Event] of a type
it is subscribed to.

It may be async or sync. A sync handler runs inline on the event loop, so keep it quick
or move blocking work to `asyncio.to_thread`: a slow sync handler stalls every other
handler and the whole server.
"""


class EventsAPI(Protocol):
    """Subscribe to the server's events from an extension.

    Reach it as `self.server.events`. Every event the server emits has an
    [`EventType`][consortium.framework.services.EventType]; a subscribed handler is
    called with each [`Event`][consortium.framework.services.Event] of that type.

    Subscriptions are not removed for you. Subscribe in a setup hook such as
    `on_setup()` and unsubscribe in the matching teardown hook, or the handler keeps
    being called after the extension is unloaded.

    Example:
        ```python
        async def on_setup(self) -> None:
            self.server.events.subscribe(EventType.STOP_SERVER, self._save)

        async def on_teardown(self) -> None:
            self.server.events.unsubscribe(EventType.STOP_SERVER, self._save)
        ```

    An event hook that only reacts to events does not need this: declare its
    `event_types` on [`BaseEventHook`][consortium.framework.event_hooks.BaseEventHook]
    instead.
    """

    @abstractmethod
    def subscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Call `handler` with every event of `event_type` from now on.

        Args:
            event_type: The type of event to receive.
            handler: The function to call with each event.

        Raises:
            AlreadySubscribedError: If `handler` is already subscribed to `event_type`.
        """

    @abstractmethod
    def unsubscribe(self, event_type: EventType, handler: EventHandler) -> None:
        """Stop calling `handler` with events of `event_type`.

        Pass the same object that was subscribed. A bound method such as `self._save`
        compares equal to itself each time it is looked up, so it can be passed again.

        Args:
            event_type: The type of event to stop receiving.
            handler: The function that was subscribed.

        Raises:
            NotSubscribedError: If `handler` is not subscribed to `event_type`.
        """


__all__ = ["Event", "EventHandler", "EventType", "EventsAPI"]
