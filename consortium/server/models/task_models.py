from datetime import datetime

from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.enums import TaskState
from consortium.api.models.event_log_models import EventLogModel
from consortium.server.models.error_models import ErrorModel


class TaskStatusModel(BaseModel):
    state: TaskState
    error: ErrorModel | None


class TaskModel(BaseModel):
    task_id: UUID4
    agent_id: UUID4
    command: str
    arguments: dict[str, JsonValue]
    status: TaskStatusModel
    event_log: EventLogModel
    datetime_created: datetime
    datetime_started: datetime | None = None
    datetime_completed: datetime | None = None
