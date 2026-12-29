"""Messages exchanged over the events WebSocket (`/api/ws/events`).

`ClientActionMessageModel` selects a request model by `action`.
`ServerMessageModel` distinguishes notifications from responses by `type`.
For responses, `success` selects the result or error model. Notifications
can arrive while the client is waiting for a response.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from pydantic_core import PydanticCustomError

from consortium.api.models.enums import EventType

# Client -> server action messages


class BaseClientActionMessageModel(BaseModel):
    """Base for client actions. Each action rejects undeclared fields."""

    model_config = ConfigDict(extra="forbid")


class EventsActionMessageModel(BaseClientActionMessageModel):
    """Subscription change for a list of distinct event names.

    The model rejects duplicate names. The server reports unknown names
    individually with `INVALID_EVENT_TYPE_ERROR`.
    """

    events: list[str]

    @field_validator("events")
    @classmethod
    def validate_unique_events(cls, events: list[str]) -> list[str]:
        """Return event names in order or raise `PydanticCustomError` for duplicates."""
        if len(events) != len(set(events)):
            raise PydanticCustomError(
                "duplicate_event_types",
                "Event types must not contain duplicates",
            )
        return events


class SubscribeActionMessageModel(EventsActionMessageModel):
    """Request delivery of the listed event types on this connection."""

    action: Literal["subscribe"]


class UnsubscribeActionMessageModel(EventsActionMessageModel):
    """Unsubscribe this connection from the listed event types."""

    action: Literal["unsubscribe"]


class GetSubscribedEventsActionMessageModel(BaseClientActionMessageModel):
    """Request the event types this connection currently receives."""

    action: Literal["get_subscribed_events"]


class GetUnsubscribedEventsActionMessageModel(BaseClientActionMessageModel):
    """Request the event types this connection does not currently receive."""

    action: Literal["get_unsubscribed_events"]


class GetAllEventsActionMessageModel(BaseClientActionMessageModel):
    """Request all event types supported by the server."""

    action: Literal["get_all_events"]


ClientActionMessageModel = Annotated[
    SubscribeActionMessageModel
    | UnsubscribeActionMessageModel
    | GetSubscribedEventsActionMessageModel
    | GetUnsubscribedEventsActionMessageModel
    | GetAllEventsActionMessageModel,
    Field(discriminator="action"),
]


# Server -> client frames


class EventsWebsocketErrorCode(StrEnum):
    """Reason the server rejected a WebSocket action."""

    INVALID_MESSAGE_FORMAT_ERROR = "INVALID_MESSAGE_FORMAT_ERROR"
    INVALID_EVENT_TYPE_ERROR = "INVALID_EVENT_TYPE_ERROR"
    FORBIDDEN_EVENT_TYPE_ERROR = "FORBIDDEN_EVENT_TYPE_ERROR"


class EventsWebsocketErrorModel(BaseModel):
    """One error in a rejected action.

    For an unknown or forbidden event, `detail` names it as `event`.
    """

    code: EventsWebsocketErrorCode
    message: str
    detail: dict[str, JsonValue] | None


class SuccessResponseMessageModel(BaseModel):
    """Acknowledgement of a successful action.

    `data` contains the requested event types for a query and is `None` for
    subscription changes.
    """

    type: Literal["response"]
    success: Literal[True]
    message: str
    data: list[EventType] | None


class ErrorResponseMessageModel(BaseModel):
    """Response listing one or more errors for a rejected action."""

    type: Literal["response"]
    success: Literal[False]
    errors: list[EventsWebsocketErrorModel] = Field(min_length=1)


ResponseMessageModel = Annotated[
    SuccessResponseMessageModel | ErrorResponseMessageModel,
    Field(discriminator="success"),
]


class EventMessageModel(BaseModel):
    """Notification delivered to subscribed handlers.

    `event_type` identifies the event and determines the contents of `data`.
    `message` is a human-readable description.
    """

    type: Literal["event"]
    event_type: EventType
    message: str
    data: dict[str, JsonValue]


ServerMessageModel = Annotated[
    EventMessageModel | ResponseMessageModel,
    Field(discriminator="type"),
]
