import copy
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Self

from loguru import logger
from pydantic import JsonValue

from consortium.api.models.enums import TaskState
from consortium.framework._core.event_logging.event_log import EventLog
from consortium.framework._core.event_logging.event_log_records import (
    CurrentProgress,
    EventLogPage,
)
from consortium.framework._core.event_logging.event_logger import EventLogger
from consortium.framework._core.utils import utc_now
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilitiesFrameworkError,
)
from consortium.server.models.logging_models import LoggerType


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
class TaskRecord:
    """Immutable snapshot of a persisted task row.

    Carries the task's fields plus the event log summary (`current_progress` and
    `total_count`) stored on the `tasks` table itself so list and delete snapshots
    never need to load `task_event_log_entries`.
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


# TODO: Find some way to subsume into Runnable Status, Runnable Status should be made
#  more reusable across different objects this is some dogshit code
class TaskStatus:
    _valid_state_transitions = {
        # A task can reach a terminal state directly from QUEUED when it never gets
        # acknowledged by the agent (denied at launch, timed out before pickup, dropped
        # or completed server side). RUNNING remains a distinct milestone meaning the
        # agent popped the launch message, `datetime_started` being None discriminates a
        # task that never ran from one that ran and finished.
        TaskState.QUEUED: {
            TaskState.RUNNING,
            TaskState.SUCCEEDED,
            TaskState.FAILED,
            TaskState.ERRORED,
        },
        TaskState.RUNNING: {
            TaskState.SUCCEEDED,
            TaskState.FAILED,
            TaskState.ERRORED,
        },
        TaskState.SUCCEEDED: set(),
        TaskState.FAILED: set(),
        TaskState.ERRORED: set(),
    }

    def __init__(self):
        self.state = TaskState.QUEUED
        self.error = None
        # Set when the delete path takes exclusive ownership of this task's teardown.
        # A claimed task is frozen: every transition is refused from that point on, so
        # a reader holding a launch message it dequeued earlier cannot promote it to
        # RUNNING after deletion already judged it deletable. Deliberately not part of
        # to_json: this is internal bookkeeping, not a client visible state.
        self._claimed_for_deletion = False

    def claim_for_deletion(self) -> bool:
        # Compare and swap that fuses "is this deletable?" with "claim it" into one
        # operation, so no suspension point can open between the test and the claim.
        # RUNNING is the one state a task cannot be deleted from. Returns False when
        # the task is running or when another caller already claimed it, making the
        # winner uniquely responsible for tearing the task down.
        if self.state == TaskState.RUNNING or self._claimed_for_deletion:
            return False
        self._claimed_for_deletion = True
        return True

    def __str__(self) -> str:
        return f"{self.state}: {self.error}" if self.error is not None else self.state

    def __repr__(self) -> str:
        return f"Status(state={self.state!r}, error={self.error!r})"

    def to_json(self):
        return {
            "state": str(self.state),
            "error": {
                "code": self.error.code,
                "message": self.error.message,
                "detail": copy.deepcopy(self.error.detail),
            }
            if isinstance(self.error, AgentCapabilitiesFrameworkError)
            else None,
        }

    def _transition_to_state(
        self,
        new_state: TaskState,
        error: AgentCapabilitiesFrameworkError | None = None,
    ):
        if self._claimed_for_deletion:
            raise AssertionError(
                f"Task was claimed for deletion, so the transition from "
                f"'{self.state}' to '{new_state}' is not permitted.",
            )
        if new_state not in self._valid_state_transitions[self.state]:
            raise AssertionError(
                f"Invalid status transition from current status '{self.state}' to new "
                f"status '{new_state}'.",
            )
        if new_state in (TaskState.FAILED, TaskState.ERRORED) and error is None:
            raise AssertionError(
                f"When transitioning to the '{new_state}' status, an error must be "
                f"provided.",
            )
        if new_state not in (TaskState.FAILED, TaskState.ERRORED) and error is not None:
            raise AssertionError(
                f"When transitioning to the '{new_state}' status, no error should be "
                f"provided.",
            )
        self.state = new_state
        self.error = error

    def _try_transition_to_state(
        self,
        new_state: TaskState,
        error: AgentCapabilitiesFrameworkError | None = None,
    ) -> bool:
        # Compare and swap: returns False rather than raising when the task has already
        # left the state the caller observed. This is for the paths that race a
        # concurrently running capability handler, where losing is an ordinary lifecycle
        # outcome and not a programming error. Because the test and the write happen in
        # one call, a caller no longer has to hold the gap between "check the state" and
        # "act on it" free of suspension points, which is what previously forced task
        # teardown to run as an uninterrupted synchronous block.
        # This is deliberately the same shape as the conditional UPDATE ... WHERE state
        # = ... that will replace it once task records live in a database, so the call
        # sites survive that migration unchanged.
        # Callers that provably own the task keep using _transition_to_state so a
        # genuine ordering mistake still fails loudly instead of being silently
        # swallowed.
        if self._claimed_for_deletion:
            return False
        if new_state not in self._valid_state_transitions[self.state]:
            return False
        self._transition_to_state(new_state=new_state, error=error)
        return True

    def _transition_to_queued(self) -> None:
        self._transition_to_state(new_state=TaskState.QUEUED)

    def _transition_to_running(self) -> None:
        self._transition_to_state(new_state=TaskState.RUNNING)

    def _transition_to_succeeded(self) -> None:
        self._transition_to_state(new_state=TaskState.SUCCEEDED)

    def _transition_to_failed(self, error: AgentCapabilitiesFrameworkError) -> None:
        self._transition_to_state(new_state=TaskState.FAILED, error=error)

    def _transition_to_errored(self, error: AgentCapabilitiesFrameworkError) -> None:
        self._transition_to_state(new_state=TaskState.ERRORED, error=error)

    def _try_transition_to_running(self) -> bool:
        return self._try_transition_to_state(new_state=TaskState.RUNNING)

    def _try_transition_to_errored(
        self, error: AgentCapabilitiesFrameworkError
    ) -> bool:
        return self._try_transition_to_state(new_state=TaskState.ERRORED, error=error)


class Task:
    def __init__(
        self,
        agent_id: str | uuid.UUID,
        command: str,
        arguments: dict[str, Any],
    ):
        self.task_id = uuid.uuid4()
        self.agent_id = uuid.UUID(str(agent_id))
        self.command = command
        self.arguments = arguments
        self.status = TaskStatus()
        self.datetime_created = utc_now()
        self.datetime_started = None
        self.datetime_completed = None
        self.logger = logger.bind(
            logger_name=f"Agent Task - {self}",
            logger_type=LoggerType.AGENT_TASK_LOGGER,
        )
        self._event_log = EventLog(subject_id=self.task_id)
        self.event_logger = EventLogger(
            store=self._event_log, system_logger=self.logger
        )

    def __str__(self) -> str:
        return f"'{self.command}' ({self.task_id})"

    def __repr__(self) -> str:
        return (
            f"Task("
            f"task_id={self.task_id!r}, "
            f"agent_id={self.agent_id!r}, "
            f"command={self.command!r}, "
            f"arguments={self.arguments!r}, "
            f"status={self.status!r},"
            f")"
        )

    def to_json(
        self,
        limit: int = 10,
        offset: int | None = None,
        include_event_log_entries: bool = True,
    ) -> dict[str, Any]:
        return {
            "task_id": str(self.task_id),
            "agent_id": str(self.agent_id),
            "command": self.command,
            "arguments": copy.deepcopy(self.arguments),
            "status": self.status.to_json(),
            "event_log": self._event_log.to_json(
                limit=limit, offset=offset, include_entries=include_event_log_entries
            ),
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_started": self.datetime_started.isoformat()
            if self.datetime_started is not None
            else None,
            "datetime_completed": self.datetime_completed.isoformat()
            if self.datetime_completed is not None
            else None,
        }
