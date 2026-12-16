"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`EventsServiceError`][consortium.server.exceptions.service_exceptions.events_service_exceptions.EventsServiceError]
        - [`EventHandlerCancelledError`][consortium.server.exceptions.service_exceptions.events_service_exceptions.EventHandlerCancelledError]
        - [`EventHandlerAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.events_service_exceptions.EventHandlerAlreadyRegisteredError]
        - [`EventHandlerNotRegisteredError`][consortium.server.exceptions.service_exceptions.events_service_exceptions.EventHandlerNotRegisteredError]
        - [`InvalidEventTypeError`][consortium.server.exceptions.service_exceptions.events_service_exceptions.InvalidEventTypeError]
"""

from consortium.framework.event_hooks import EventType
from consortium.framework.services.errors import (
    AlreadySubscribedError,
    NotSubscribedError,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class EventsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the events service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "EVENTS_SERVICE_ERROR"


class EventHandlerCancelledError(EventsServiceError):
    """Reported in the `ExceptionGroup` raised by `trigger_event` for a handler that
    ended with `asyncio.CancelledError` before it finished, usually because it awaited
    something that was cancelled under it.

    It stands in for the `CancelledError`, which is its `__cause__`: an
    `ExceptionGroup` cannot hold a `BaseException`, and the handler's cancellation is
    not the sender's, so it must not reach the sender as one.
    """

    code = "EVENT_HANDLER_CANCELLED_ERROR"

    def __init__(self, event_type: EventType, event_handler_str: str):
        super().__init__(
            message=(
                f"Event handler {event_handler_str} was cancelled before it finished "
                f"handling event {event_type}."
            ),
            detail={
                "event_type": str(event_type),
                "event_handler": event_handler_str,
            },
        )


class EventHandlerAlreadyRegisteredError(EventsServiceError, AlreadySubscribedError):
    """Raised when the provided event handler is already registered for the specified
    event type in the events service.
    """

    code = "EVENT_HANDLER_ALREADY_REGISTERED_ERROR"

    def __init__(self, event_type: EventType):
        super().__init__(
            message=(
                f"Failed to register the provided event handler for event "
                f"{event_type}. The provided event handler is already registered for "
                f"that event."
            ),
        )


class EventHandlerNotRegisteredError(EventsServiceError, NotSubscribedError):
    """Raised when the requested event handler is not registered for the specified event
    type in the events service.
    """

    code = "EVENT_HANDLER_NOT_REGISTERED_ERROR"

    def __init__(self, event_type: EventType):
        super().__init__(
            message=(
                f"Failed to deregister the requested event handler for event "
                f"{event_type}. The requested event handler is not registered for "
                f"that event."
            ),
        )


class InvalidEventTypeError(EventsServiceError):
    """Raised when the provided event type does not correspond to a valid `EventType`
    member.
    """

    code = "INVALID_EVENT_TYPE_ERROR"

    def __init__(self, event_type: str):
        super().__init__(
            message=(
                f"Failed to register the provided event handler for event type "
                f"'{event_type}'. The provided event type does not correspond to a "
                f"valid `EventType` member. Check that the event type is one of the "
                f"values defined in `EventType`."
            ),
            detail={
                "event_type": str(event_type),
            },
        )
