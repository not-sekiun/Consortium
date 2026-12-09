from datetime import datetime

from pydantic import BaseModel, Field, JsonValue

from consortium.api.models.enums import EventLogEntryType

# Wire models: every field is one the server always sends, so each is required and none
# has a default. A default here would let a client silently invent a value (a local
# timestamp, an empty payload) for a field the server failed to send.


class CurrentProgressModel(BaseModel):
    percent_complete: float = Field(ge=0.0, le=100.0)
    message: str | None
    data: dict[str, JsonValue]
    datetime_reported: datetime


class EventLogEntryModel(BaseModel):
    sequence: int
    event_type: EventLogEntryType
    message: str | None
    data: dict[str, JsonValue]
    datetime_reported: datetime


class EventLogModel(BaseModel):
    current_progress: CurrentProgressModel | None
    total_count: int
    entries: list[EventLogEntryModel]
