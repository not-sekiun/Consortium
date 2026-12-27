import uuid
from collections.abc import Mapping
from typing import Any

from pydantic import JsonValue

from consortium.api.models.enums import EventLogEntryType
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.event_logging.event_log_store import EventLogStore


class EventLogger:
    """Public asynchronous interface for recording structured events against a subject's event log.

    An event logger wraps an event log store and exposes typed async methods (`success`,
    `failure`, `info`, `warning`, `error`, `artifact`) for recording client-facing
    events, along with progress reporting (`update_progress`, `clear_progress`). Each
    recorded event is optionally mirrored to a system logger (loguru), so events
    surface both in the client-facing event log and in the server's log stream.

    Agent tasks, listeners, agent generators, plugins, and event hooks each expose an
    event logger as `self.event_logger` for reporting their activity. Related child
    units (such as an agent generator's build steps) can share a single underlying
    event log store through `create_child_logger` so their events appear together in
    one consolidated log.
    """

    # loguru has no native FAILURE or ARTIFACT level, so they're mapped to the
    # closest equivalent. Adjust this mapping if a different one is preferred.
    _LOGURU_LEVELS: dict[EventLogEntryType, str] = {
        EventLogEntryType.SUCCESS: "SUCCESS",
        EventLogEntryType.INFO: "INFO",
        EventLogEntryType.WARNING: "WARNING",
        EventLogEntryType.FAILURE: "ERROR",
        EventLogEntryType.ERROR: "CRITICAL",
        EventLogEntryType.ARTIFACT: "INFO",
    }

    def __init__(
        self,
        store: EventLogStore,
        system_logger: Any = None,
        mirror_to_logger: bool = True,
    ) -> None:
        """Wrap an event log store and, optionally, a system logger to mirror entries to.

        Args:
            store: The underlying event log store that recorded events and progress
                updates are written to and read from.
            system_logger: Optional loguru logger that recorded events are mirrored to
                at the mapped severity level. If None, events are recorded to the store
                only.
            mirror_to_logger: Whether to mirror events to the system logger by default.
                Individual logging calls can override this per call via their own
                `mirror_to_logger` argument.
        """
        self.mirror_to_logger = mirror_to_logger

        self._store = store
        self._system_logger = system_logger

    def _mirror_entry(
        self,
        entry_type: EventLogEntryType,
        message: str,
        mirror_to_logger: bool | None,
    ) -> None:
        should_log = (
            mirror_to_logger if mirror_to_logger is not None else self.mirror_to_logger
        )
        if should_log and self._system_logger is not None:
            self._system_logger.log(self._LOGURU_LEVELS[entry_type], message)

    async def log_event(
        self,
        event_type: EventLogEntryType,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log an event of any type to the event log and optionally mirror it to the
        system logger.

        Args:
            event_type: The type of event to log.
            message: Human-readable message to record.
            data: Optional structured data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry with its assigned sequence number and
            timestamp.
        """
        entry = await self._store.append(
            event_type=event_type,
            message=message,
            data=data,
        )
        self._mirror_entry(
            entry_type=event_type,
            message=message,
            mirror_to_logger=mirror_to_logger,
        )
        return entry

    async def success(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log a SUCCESS event to the event log and optionally mirror it to the
        system logger.

        Args:
            message: Human-readable description of the successful action or result.
            data: Optional structured data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.SUCCESS,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def failure(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log a FAILURE event to the event log and optionally mirror it to the
        system logger.

        Args:
            message: Human-readable description of the failure condition.
            data: Optional structured diagnostic data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.FAILURE,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def info(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log an INFO event to the event log and optionally mirror it to the
        system logger.

        Args:
            message: Human-readable informational message to record.
            data: Optional structured data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.INFO,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def warning(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log a WARNING event to the event log and optionally mirror it to the
        system logger.

        Args:
            message: Human-readable warning message to record.
            data: Optional structured data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.WARNING,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def artifact(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log an ARTIFACT event to the event log and optionally mirror it to the
        system logger.

        Used to signal that a file, binary blob, or other collectible output was
        produced.

        Args:
            message: Human-readable description or filename of the artifact.
            data: Optional structured metadata to attach to the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.ARTIFACT,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def error(
        self,
        message: str,
        data: Mapping[str, JsonValue] | None = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogEntry:
        """Log an ERROR event to the event log and optionally mirror it to the
        system logger.

        Args:
            message: Human-readable error message to record.
            data: Optional structured data to include with the event.
            mirror_to_logger: Overrides the instance default for this call.

        Returns:
            The recorded event log entry.
        """
        return await self.log_event(
            event_type=EventLogEntryType.ERROR,
            message=message,
            data=data,
            mirror_to_logger=mirror_to_logger,
        )

    async def update_progress(
        self,
        message: str | None = None,
        percent_complete: float = 0.0,
        data: Mapping[str, JsonValue] | None = None,
    ) -> CurrentProgress:
        """Report a partial progress update on the event log.

        Progress replaces any previous progress snapshot and does not add an entry or
        increment the total entry count.

        Args:
            message: Optional human-readable status message to accompany the update.
            percent_complete: Completion percentage as a value from 0.0 to 100.0.
            data: Optional structured data to include with the progress update.

        Returns:
            The recorded progress snapshot.

        Raises:
            ValueError: If `percent_complete` is outside the range `0.0` to `100.0`.
        """
        return await self._store.update_progress(
            message=message,
            percent_complete=percent_complete,
            data=data,
        )

    async def clear_progress(self) -> None:
        """Clear the current progress update on the event log."""
        await self._store.clear_progress()

    def create_child_logger(
        self,
        system_logger: Any = None,
        mirror_to_logger: bool | None = None,
    ) -> EventLogger:
        """Create a new event logger that shares this logger's underlying store.

        The returned logger writes into the same event log store as this one, so
        entries recorded through either logger appear together in a single consolidated
        log. The child mirrors its entries to its own provided system logger, allowing
        child units (such as an agent generator's build steps) to report into one
        shared event log while still attributing their mirrored log lines to their own
        system logger.

        Args:
            system_logger: System logger the child mirrors its entries to. If None, the
                child records to the shared store without mirroring.
            mirror_to_logger: Default mirroring behaviour for the child. If None, the
                parent's current default is inherited.

        Returns:
            A new event logger backed by this logger's store, mirroring to the provided
            system logger.
        """
        return EventLogger(
            store=self._store,
            system_logger=system_logger,
            mirror_to_logger=self.mirror_to_logger
            if mirror_to_logger is None
            else mirror_to_logger,
        )

    async def get_events(
        self, limit: int = 10, offset: int | None = None
    ) -> list[EventLogEntry]:
        """Retrieve events from the event log.

        Args:
            limit: Maximum number of event log entries to return.
            offset: Sequence offset to start from. If None, returns the most recent
                entries up to `limit`; negative values count back from the highest
                sequence number.

        Returns:
            The selected window of event log entries, ordered by sequence.
        """
        page = await self._store.read_page(
            limit=limit,
            offset=offset,
            include_entries=True,
        )
        return list(page.entries)

    async def get_page(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_entries: bool = True,
    ) -> EventLogPage:
        """Retrieve a page snapshot from the event log.

        Args:
            limit: Maximum number of entries to include.
            offset: Sequence offset to start from. If None, returns the most recent
                entries up to `limit`; negative values count back from the highest
                sequence number.
            include_entries: When False, entries are omitted while current progress
                and total count are still reported.

        Returns:
            The event log page carrying current progress, total entry count, and the
            selected window of entries.
        """
        return await self._store.read_page(
            limit=limit,
            offset=offset,
            include_entries=include_entries,
        )

    async def get_current_progress(self) -> CurrentProgress | None:
        """Retrieve the most recently reported progress update, if any.

        Returns:
            The most recently reported progress update, or None if none is active.
        """
        page = await self._store.read_page(
            limit=0,
            offset=None,
            include_entries=False,
        )
        return page.current_progress

    async def get_total_count(self) -> int:
        """Retrieve the total number of entries recorded in the event log.

        Returns:
            The total number of entries recorded in the event log.
        """
        page = await self._store.read_page(
            limit=0,
            offset=None,
            include_entries=False,
        )
        return page.total_count

    async def to_json(
        self, limit: int = 10, offset: int | None = None, include_entries: bool = True
    ) -> dict[str, JsonValue]:
        """Serialize the wrapped log to a JSON-compatible dict.

        Args:
            limit: Maximum number of entries to include.
            offset: Sequence offset to start from. If None, returns the most recent
                entries up to `limit`; negative values count back from the highest
                sequence number.
            include_entries: When False, the entries list is omitted (serialized as an
                empty list) while current progress and total count are still reported.
                Used by collection endpoints to keep responses bounded regardless of how
                many resources they return.

        Returns:
            A JSON-compatible dict with the current progress, total entry count, and
            the selected window of entries.
        """
        page = await self._store.read_page(
            limit=limit,
            offset=offset,
            include_entries=include_entries,
        )
        return page.to_json()

    @property
    def subject_id(self) -> uuid.UUID:
        """The UUID of the subject this log is attached to.

        Returns:
            The UUID of the subject (task, listener, generator, plugin, or event hook)
            this log belongs to.
        """
        return self._store.subject_id
