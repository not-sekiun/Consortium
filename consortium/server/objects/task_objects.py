import copy
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Self

from pydantic import JsonValue

from consortium.api.models.enums import TaskState
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogPage,
)
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilitiesFrameworkError,
)


@dataclass(frozen=True, slots=True)
class TaskErrorRecord:
    """Immutable snapshot of a task's terminal error stored in SQL."""

    code: str
    message: str
    detail: dict[str, JsonValue] | None = None

    @classmethod
    def from_framework_error(cls, error: AgentCapabilitiesFrameworkError) -> Self:
        return cls(
            code=error.code,
            message=error.message,
            detail=copy.deepcopy(error.detail) if error.detail is not None else None,
        )

    def to_json(self) -> dict[str, JsonValue]:
        return {
            "code": self.code,
            "message": self.message,
            "detail": copy.deepcopy(self.detail) if self.detail is not None else None,
        }


@dataclass(frozen=True, slots=True)
class Task:
    """Immutable snapshot of a persisted task row.

    SQL is authoritative for a task's state, timestamps, error, progress snapshot, and
    event log entries; in-memory code holds only detached `Task` snapshots returned by
    `TasksDatabase`, so task state can never go stale.

    Carries the event log summary (`current_progress` and `total_count`) stored on the
    `tasks` table itself so list and delete snapshots never need to load
    `task_event_log_entries`.
    """

    task_id: uuid.UUID
    agent_id: uuid.UUID
    command: str
    arguments: dict[str, JsonValue]
    state: TaskState
    error: TaskErrorRecord | None
    current_progress: CurrentProgress | None
    total_count: int
    datetime_created: datetime
    datetime_started: datetime | None
    datetime_completed: datetime | None

    def __str__(self) -> str:
        return f"'{self.command}' ({self.task_id})"

    @property
    def status_text(self) -> str:
        """Human-readable status summary matching the previous TaskStatus.__str__."""
        if self.error is not None:
            return f"{self.state}: {self.error.message}"
        return str(self.state)

    def to_event_log_summary(self) -> EventLogPage:
        current_progress = (
            CurrentProgress(
                percent_complete=self.current_progress.percent_complete,
                message=self.current_progress.message,
                data=copy.deepcopy(self.current_progress.data),
                datetime_reported=self.current_progress.datetime_reported,
            )
            if self.current_progress is not None
            else None
        )
        return EventLogPage(
            current_progress=current_progress,
            total_count=self.total_count,
            entries=(),
        )

    def to_json(
        self,
        event_log_page: EventLogPage | None = None,
    ) -> dict[str, JsonValue]:
        page = (
            event_log_page
            if event_log_page is not None
            else self.to_event_log_summary()
        )
        return {
            "task_id": str(self.task_id),
            "agent_id": str(self.agent_id),
            "command": self.command,
            "arguments": copy.deepcopy(self.arguments),
            "status": {
                "state": str(self.state),
                "error": self.error.to_json() if self.error is not None else None,
            },
            "event_log": page.to_json(),
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_started": self.datetime_started.isoformat()
            if self.datetime_started is not None
            else None,
            "datetime_completed": self.datetime_completed.isoformat()
            if self.datetime_completed is not None
            else None,
        }
