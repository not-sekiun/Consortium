"""The event logging framework records what a runnable or a task did, for clients to read.

Listeners, agent generators, plugins, event hooks and agent capabilities write to their
event log through an [`EventLogger`][consortium.framework.event_logging.EventLogger], as
`self.event_logger`. Reading a log back returns an
[`EventLogPage`][consortium.framework.event_logging.EventLogPage] of
[`EventLogEntry`][consortium.framework.event_logging.EventLogEntry] records, with the
[`CurrentProgress`][consortium.framework.event_logging.CurrentProgress] last reported.
"""

from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogEntry,
    EventLogPage,
)
from consortium.framework._core.event_logging.event_logger import EventLogger

__all__ = ["CurrentProgress", "EventLogEntry", "EventLogPage", "EventLogger"]
