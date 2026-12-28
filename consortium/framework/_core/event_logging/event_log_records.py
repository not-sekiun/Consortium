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
    """The progress last reported to an event log.

    Attributes:
        percent_complete: How much is done, from 0 to 100.
        message: What was being done, if given.
        data: Structured data reported with the progress.
        datetime_reported: When the progress was reported, in UTC.
    """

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
    """One event recorded in an event log.

    Attributes:
        sequence: The position of the entry in its log.
        event_type: The kind of event.
        message: A human-readable description of the event, if given.
        data: Structured data recorded with the event.
        datetime_reported: When the event was recorded, in UTC.
    """

    sequence: int
    event_type: EventLogEntryType
    message: str | None = None
    data: dict[str, JsonValue] = field(default_factory=dict)
    datetime_reported: datetime = field(default_factory=utc_now)


@dataclass(frozen=True, slots=True)
class EventLogPage:
    """Part of an event log, with the totals of the whole log.

    Attributes:
        current_progress: The progress last reported, or `None` if there is none.
        total_count: The number of entries in the whole log.
        entries: The entries on this page.
    """

    current_progress: CurrentProgress | None
    total_count: int
    entries: tuple[EventLogEntry, ...] = ()

    def to_json(self) -> dict[str, JsonValue]:
        """Returns the page as JSON-compatible data."""
        return {
            "current_progress": to_jsonable_python(self.current_progress),
            "total_count": self.total_count,
            "entries": [to_jsonable_python(entry) for entry in self.entries],
        }
