from datetime import datetime

from pydantic import BaseModel, Field, JsonValue

from consortium.api.models.enums import EventLogEntryType

# Wire models: every field is one the server always sends, so each is required and none
# has a default. A default here would let a client silently invent a value (a local
# timestamp, an empty payload) for a field the server failed to send.


class CurrentProgressModel(BaseModel):
    """Latest progress report with completion expressed as a percentage from 0 to 100."""

    percent_complete: float = Field(ge=0.0, le=100.0)
    message: str | None
    data: dict[str, JsonValue]
    datetime_reported: datetime


class EventLogEntryModel(BaseModel):
    """One entry in a resource's event log.

    `sequence` counts from zero within this log and stays the same across pages.
    """

    sequence: int
    event_type: EventLogEntryType
    message: str | None
    data: dict[str, JsonValue]
    datetime_reported: datetime


class EventLogModel(BaseModel):
    """A page of log entries in ascending sequence order.

    `total_count` covers the entire log. List responses leave `entries` empty
    even when the count is positive. `current_progress` is independent of the
    page and is `None` when progress is unavailable or has been cleared.
    """

    current_progress: CurrentProgressModel | None
    total_count: int
    entries: list[EventLogEntryModel]
