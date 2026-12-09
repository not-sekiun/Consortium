"""Wire models for the events websocket (`/api/ws/events`).

Client to server: action messages, discriminated on `action`. Server to client: event
frames (`type: "event"`) and response frames (`type: "response"`), the latter
discriminated on `success`. Every response answers the client's most recent action
message; event frames may arrive at any time.
"""

from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator
from pydantic_core import PydanticCustomError

from consortium.api.models.enums import EventType

# Client -> server action messages


# Unknown fields are forbidden so actions that take no `events` field reject unexpected
# payload keys.
class BaseClientActionMessageModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


# Event strings stay unvalidated here so unknown event types return per-event errors
# (`EventsWebsocketErrorCode.INVALID_EVENT_TYPE_ERROR`) rather than a format error.
class EventsActionMessageModel(BaseClientActionMessageModel):
    events: list[str]

    @field_validator("events")
    @classmethod
    def validate_unique_events(cls, events: list[str]) -> list[str]:
        if len(events) != len(set(events)):
            raise PydanticCustomError(
                "duplicate_event_types",
                "Event types must not contain duplicates",
            )
        return events


class SubscribeActionMessageModel(EventsActionMessageModel):
    action: Literal["subscribe"]


class UnsubscribeActionMessageModel(EventsActionMessageModel):
    action: Literal["unsubscribe"]


class GetSubscribedEventsActionMessageModel(BaseClientActionMessageModel):
    action: Literal["get_subscribed_events"]


class GetUnsubscribedEventsActionMessageModel(BaseClientActionMessageModel):
    action: Literal["get_unsubscribed_events"]


class GetAllEventsActionMessageModel(BaseClientActionMessageModel):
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
    INVALID_MESSAGE_FORMAT_ERROR = "INVALID_MESSAGE_FORMAT_ERROR"
    INVALID_EVENT_TYPE_ERROR = "INVALID_EVENT_TYPE_ERROR"


class EventsWebsocketErrorModel(BaseModel):
    code: EventsWebsocketErrorCode
    message: str
    detail: dict[str, JsonValue] | None


class SuccessResponseMessageModel(BaseModel):
    type: Literal["response"]
    success: Literal[True]
    message: str
    # The event types for the `get_*_events` actions; `null` for subscribe and
    # unsubscribe.
    data: list[EventType] | None


class ErrorResponseMessageModel(BaseModel):
    type: Literal["response"]
    success: Literal[False]
    errors: list[EventsWebsocketErrorModel] = Field(min_length=1)


ResponseMessageModel = Annotated[
    SuccessResponseMessageModel | ErrorResponseMessageModel,
    Field(discriminator="success"),
]


class EventMessageModel(BaseModel):
    type: Literal["event"]
    event_type: EventType
    message: str
    # Free-form per event type; see `consortium.framework.event_hooks`.
    data: dict[str, JsonValue]


ServerMessageModel = Annotated[
    EventMessageModel | ResponseMessageModel,
    Field(discriminator="type"),
]
