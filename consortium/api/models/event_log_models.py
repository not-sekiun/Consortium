from datetime import datetime

from pydantic import BaseModel, Field, JsonValue

from consortium.api.models._time import utc_now
from consortium.api.models.enums import EventLogEntryType


class CurrentProgressModel(BaseModel):
    percent_complete: float = Field(ge=0.0, le=100.0, default=0.0)
    message: str | None = None
    data: dict[str, JsonValue] = {}
    datetime_reported: datetime = Field(default_factory=utc_now)


class EventLogEntryModel(BaseModel):
    sequence: int
    event_type: EventLogEntryType
    message: str | None = None
    data: dict[str, JsonValue] = {}
    datetime_reported: datetime = Field(default_factory=utc_now)


class EventLogModel(BaseModel):
    current_progress: CurrentProgressModel | None
    total_count: int
    entries: list[EventLogEntryModel]
