from dataclasses import dataclass, field
from datetime import datetime

from pydantic import JsonValue
from pydantic_core import to_jsonable_python

from consortium.api.models.enums import EventLogEntryType
from consortium.framework._core.utils import utc_now

# The framework's own records of an event log. Stores create, stamp and return them; the
# wire shapes clients receive are the separate models in
# consortium.api.models.event_log_models, built from EventLogPage.to_json().


@dataclass(frozen=True, slots=True)
class CurrentProgress:
    percent_complete: float = 0.0
    message: str | None = None
    data: dict[str, JsonValue] = field(default_factory=dict)
    datetime_reported: datetime = field(default_factory=utc_now)

    def __post_init__(self) -> None:
        # Stored as a float, as the wire model reports it, even when given an int.
        object.__setattr__(self, "percent_complete", float(self.percent_complete))
        if not 0.0 <= self.percent_complete <= 100.0:
            raise ValueError(
                f"percent_complete must be between 0 and 100, got "
                f"{self.percent_complete!r}"
            )


@dataclass(frozen=True, slots=True)
class EventLogEntry:
    sequence: int
    event_type: EventLogEntryType
    message: str | None = None
    data: dict[str, JsonValue] = field(default_factory=dict)
    datetime_reported: datetime = field(default_factory=utc_now)


@dataclass(frozen=True, slots=True)
class EventLogPage:
    current_progress: CurrentProgress | None
    total_count: int
    entries: tuple[EventLogEntry, ...] = ()

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "current_progress": to_jsonable_python(self.current_progress),
            "total_count": self.total_count,
            "entries": [to_jsonable_python(entry) for entry in self.entries],
        }
