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
    """The error that ended a task."""

    code: str
    message: str
    detail: dict[str, JsonValue] | None = None

    @classmethod
    def from_framework_error(cls, error: AgentCapabilitiesFrameworkError) -> Self:
        """Creates the record of a framework error."""
        return cls(
            code=error.code,
            message=error.message,
            detail=copy.deepcopy(error.detail) if error.detail is not None else None,
        )

    def to_json(self) -> dict[str, JsonValue]:
        """Serializes the error to a JSON-compatible dictionary."""
        return {
            "code": self.code,
            "message": self.message,
            "detail": copy.deepcopy(self.detail) if self.detail is not None else None,
        }


@dataclass(frozen=True, slots=True)
class Task:
    """An immutable snapshot of a task, as it was when the server returned it.

    Get the task again from `tasks_service` to see its current state. The snapshot holds
    a summary of the event log (`current_progress` and `total_count`), not its entries.
    """

    task_id: uuid.UUID
    agent_id: uuid.UUID
    command: str
    arguments: dict[str, JsonValue]
    # The channels opened for the task's capability, by the name it declared them under.
    # Only says which channel IDs belong to the task: they do not outlive the server.
    channels: dict[str, dict[str, str]]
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
        """A human-readable summary of the state, with the message of the error if any."""
        if self.error is not None:
            return f"{self.state}: {self.error.message}"
        return str(self.state)

    def to_event_log_summary(self) -> EventLogPage:
        """Returns the event log without its entries."""
        return EventLogPage(
            current_progress=copy.deepcopy(self.current_progress),
            total_count=self.total_count,
            entries=(),
        )

    def to_json(
        self,
        event_log_page: EventLogPage | None = None,
    ) -> dict[str, JsonValue]:
        """Serializes the task to a JSON-compatible dictionary.

        Args:
            event_log_page: The part of the event log to include. When `None`, only the
                summary is included.
        """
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
            "channels": copy.deepcopy(self.channels),
            "event_log": page.to_json(),
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_started": self.datetime_started.isoformat()
            if self.datetime_started is not None
            else None,
            "datetime_completed": self.datetime_completed.isoformat()
            if self.datetime_completed is not None
            else None,
        }
