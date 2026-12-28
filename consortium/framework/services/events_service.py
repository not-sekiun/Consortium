from abc import abstractmethod
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import EventType

if TYPE_CHECKING:
    from consortium.framework.event_hooks._event import Event
    from consortium.framework.framework_types import JSON


class EventsServiceProtocol(Protocol):
    """Delivers events to the handlers registered for their type."""

    @abstractmethod
    def register_event_handler_to_event_type(
        self,
        event_type: EventType,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> None:
        """Registers an event handler for the specified event type.

        Args:
            event_type: The event type to subscribe the handler to.
            event_handler: A callable that accepts an `Event` and is invoked whenever
                the event type is triggered. It may be async or sync. A sync handler
                runs inline on the event loop while it executes, so keep it quick or
                offload blocking work with `asyncio.to_thread`; a slow sync handler
                stalls every other handler and the loop.

        Raises:
            InvalidEventTypeError: If the provided event type does not correspond to a
                valid `EventType` member.
            EventHandlerAlreadyRegisteredError: If the same handler is already
                registered for the given event type.
        """

    @abstractmethod
    def deregister_event_handler_from_event_type(
        self,
        event_type: EventType,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> None:
        """Removes a previously registered event handler from the specified event type.

        Args:
            event_type: The event type to unsubscribe the handler from.
            event_handler: The handler to remove.

        Raises:
            EventHandlerNotRegisteredError: If the handler is not currently registered
                for the given event type.
        """

    @abstractmethod
    def get_registered_event_handlers_from_event_type(
        self,
        event_type: EventType,
    ) -> list[Callable[[Event], Awaitable[None] | None]]:
        """Returns all handlers currently registered for the specified event type.

        Args:
            event_type: The event type whose handlers to retrieve.

        Returns:
            A copy of the list of registered handlers, so changing it changes nothing
            here. Empty if no handlers are registered for the event type.
        """

    @abstractmethod
    def get_event_types_from_registered_event_handler(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> list[EventType]:
        """Returns all event types that the given handler is currently registered for.

        Args:
            event_handler: The handler to look up.

        Returns:
            A list of event types the handler is subscribed to. Empty if the handler is
            not registered for any event type.
        """

    @abstractmethod
    def get_all_event_types(self) -> list[EventType]:
        """Returns all supported event types.

        Returns:
            A list of all values from the `EventType` enum.
        """

    @abstractmethod
    def deregister_event_handler_from_all_event_types(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
    ) -> list[EventType]:
        """Removes an event handler from every event type it is registered for.

        Driven by what is registered here, not by what the handler's owner declared, so
        subscriptions added or removed at runtime are accounted for.

        Args:
            event_handler: The handler to remove.

        Returns:
            The event types it was removed from. Empty if it was not registered.
        """

    @abstractmethod
    async def deregister_event_handler_from_all_event_types_and_wait(
        self,
        event_handler: Callable[[Event], Awaitable[None] | None],
        timeout: float | None = 5,
        deregistered: list[EventType] | None = None,
    ) -> tuple[list[EventType], bool]:
        """Removes an event handler from every event type, then waits for the
        invocations of it that are running to finish.

        Meant for a caller's own handlers: called on another extension's handler, it
        unsubscribes that extension without telling it, and nothing subscribes it
        again.

        Once it returns with nothing left running, the handler is not running and will
        not be invoked again, including for an event triggered before it was removed
        that has not reached it yet. That is what lets its owner be torn down safely.
        An invocation running in the task that calls this is not waited for: that would
        wait for itself. A running invocation that subscribes the handler again is
        undone once it finishes.

        Args:
            event_handler: The handler to remove.
            timeout: The seconds to wait for the running invocations. Keep it finite:
                `None` waits for as long as they run, forever for a handler that is
                stuck, or that waits, through another task, on the caller.
            deregistered: If given, every event type removed that it does not hold yet
                is also appended to it as it is removed, so a caller that is cancelled
                while this waits still knows what to restore, including types a running
                invocation subscribed the handler to meanwhile.

        Returns:
            The event types it was removed from (to restore them if the caller gives
            up), and whether nothing of it was left running. `False` means `timeout`
            ran out first: it is removed, but still running.
        """

    @abstractmethod
    async def trigger_event(
        self, event_type: EventType, message: str = "", data: JSON | None = None
    ) -> None:
        """Triggers an event, invoking all handlers registered for the given event type.

        Handlers run concurrently. A handler that fails or is cancelled does not affect
        the others (one the server cancelled to tear its event hook down is not
        reported at all): every failure is collected and re-raised together as an
        `ExceptionGroup` once all handlers have finished. A handler that ends with
        `asyncio.CancelledError` is reported as an `EventHandlerCancelledError` (the
        `CancelledError` is its `__cause__`), not as a `CancelledError`, which an
        `ExceptionGroup` cannot hold and which would read as the sender's own
        cancellation. Event hooks that raise the `EventHookTriggerError` of
        `consortium.framework.signal_exceptions.event_hooks_signal_exceptions` from
        `on_triggered()` have it replaced with the `EventHookTriggerError` of
        `consortium.framework.service_exceptions.event_hooks_service_exceptions`, which
        carries the original message and `detail`.

        Because handlers run concurrently, and events can be triggered while others are
        still being handled, a handler may be entered again before an earlier call has
        returned. Handlers that mutate shared state across an `await` must guard it, and
        no ordering is guaranteed between handlers or between triggers.

        Args:
            event_type: The type of event to trigger.
            message: A human-readable description of the event.
            data: Structured data payload associated with the event. Defaults to an
                empty dict when `None`.

        Raises:
            ExceptionGroup: If one or more handlers fail. May contain the
                `EventHookTriggerError` of `event_hooks_service_exceptions` for an event
                hook that raised the signal of that name, `EventHandlerCancelledError`
                for a handler that was cancelled, and any other exception a handler
                raised.
            asyncio.CancelledError: If the caller awaiting this method is itself
                cancelled, in which case the pending handlers are cancelled too.
        """
