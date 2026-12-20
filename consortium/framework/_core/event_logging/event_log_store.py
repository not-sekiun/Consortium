import uuid
from collections.abc import Mapping
from typing import Protocol

from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)


# Storage boundary between EventLogger (framework) and concrete stores (in-memory
# EventLog here, SQL-backed task store in the server layer). Kept in the framework
# package so framework code never imports server database classes.
class EventLogStore(Protocol):
    @property
    def subject_id(self) -> uuid.UUID: ...

    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> EventLogEntry: ...

    async def update_progress(
        self,
        percent_complete: float = 0.0,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> CurrentProgress: ...

    async def clear_progress(self) -> None: ...

    async def read_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage: ...
