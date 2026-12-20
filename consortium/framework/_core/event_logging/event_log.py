import copy
import uuid
from collections.abc import Mapping

from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)


def _clone_entry(entry: EventLogEntry) -> EventLogEntry:
    return EventLogEntry(
        sequence=entry.sequence,
        event_type=entry.event_type,
        message=entry.message,
        data=copy.deepcopy(entry.data),
        datetime_reported=entry.datetime_reported,
    )


def _clone_progress(progress: CurrentProgress | None) -> CurrentProgress | None:
    if progress is None:
        return None
    return CurrentProgress(
        percent_complete=progress.percent_complete,
        message=progress.message,
        data=copy.deepcopy(progress.data),
        datetime_reported=progress.datetime_reported,
    )


# In-memory implementation of EventLogStore. Extensions whose logs are not persisted
# keep an instance of this store so their synchronous to_json() can read directly while
# EventLogger talks to every store through the async EventLogStore protocol.
class EventLog:
    def __init__(self, subject_id: uuid.UUID) -> None:
        self.subject_id = subject_id
        self.current_progress: CurrentProgress | None = None

        self._events: list[EventLogEntry] = []
        self._sequence = 0

    def _select_entries(
        self, limit: int = 10, offset: int | None = None
    ) -> tuple[EventLogEntry, ...]:
        if limit <= 0 or not self._events:
            return ()

        sequences = [event.sequence for event in self._events]
        min_seq = min(sequences)
        max_seq = max(sequences)

        # If offset is None, return the tail (entries with highest sequence numbers).
        if offset is None:
            start_seq = max(min_seq, max_seq - limit + 1)
            filtered_events = [
                event for event in self._events if event.sequence >= start_seq
            ]
            selected = sorted(filtered_events, key=lambda e: e.sequence)[-limit:]
            return tuple(_clone_entry(entry=event) for event in selected)

        # Negative offsets count back from the highest sequence number.
        if offset < 0:
            start_seq = max(min_seq, max_seq + offset + 1)
            end_seq = start_seq + limit - 1
        else:
            start_seq = offset
            end_seq = offset + limit - 1

        filtered_events = [
            event for event in self._events if start_seq <= event.sequence <= end_seq
        ]
        selected = sorted(filtered_events, key=lambda e: e.sequence)
        return tuple(_clone_entry(entry=event) for event in selected)

    def snapshot(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        return EventLogPage(
            current_progress=_clone_progress(progress=self.current_progress),
            total_count=len(self._events),
            # Collection endpoints pass include_entries=False so the potentially large
            # per-resource entry list is dropped; total_count still reports how many
            # entries exist so clients can page them via the detail endpoint.
            entries=self._select_entries(limit=limit, offset=offset)
            if include_entries
            else (),
        )

    def to_json(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> dict[str, JsonValue]:
        return self.snapshot(
            limit=limit,
            offset=offset,
            include_entries=include_entries,
        ).to_json()

    async def append(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
    ) -> EventLogEntry:
        entry = EventLogEntry(
            sequence=self._sequence,
            event_type=event_type,
            message=message,
            data=copy.deepcopy(dict(data)) if data is not None else {},
        )
        self._events.append(entry)
        self._sequence += 1
        return _clone_entry(entry=entry)

    async def update_progress(
        self,
        percent_complete: float = 0.0,
        message: str | None = None,
        data: Mapping[str, JsonValue] | None = None,
    ) -> CurrentProgress:
        progress = CurrentProgress(
            percent_complete=percent_complete,
            message=message,
            data=copy.deepcopy(dict(data)) if data is not None else {},
        )
        self.current_progress = progress
        cloned = _clone_progress(progress=progress)
        assert cloned is not None
        return cloned

    async def clear_progress(self) -> None:
        self.current_progress = None

    async def read_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        return self.snapshot(
            limit=limit,
            offset=offset,
            include_entries=include_entries,
        )
