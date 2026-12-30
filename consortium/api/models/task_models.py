from datetime import datetime
from typing import Literal

from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.channel_models import TaskChannelModel
from consortium.api.models.enums import TaskState
from consortium.api.models.error_models import ErrorModel
from consortium.api.models.event_log_models import EventLogModel

TaskSort = Literal["datetime_created", "-datetime_created"]
"""The order of a list of tasks: a field, or `-field` for descending."""


class TaskStatusModel(BaseModel):
    """Task state and the associated error for a `FAILED` or `ERRORED` task."""

    state: TaskState
    error: ErrorModel | None


class TaskModel(BaseModel):
    """Task snapshot with its status, timestamps and event log.

    A task can reach a terminal state without starting, so `datetime_started`
    can be `None` even when `datetime_completed` is set.

    `channels` holds the channels opened for the task's capability, by name. Once the task
    ends, a channel lasts only until its output has been read, the task is deleted, its
    agent is removed or the server stops.
    """

    task_id: UUID4
    agent_id: UUID4
    command: str
    arguments: dict[str, JsonValue]
    status: TaskStatusModel
    channels: dict[str, TaskChannelModel]
    event_log: EventLogModel
    datetime_created: datetime
    datetime_started: datetime | None
    datetime_completed: datetime | None
