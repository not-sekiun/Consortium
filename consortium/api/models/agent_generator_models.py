from typing import Any, Literal

from pydantic import BaseModel

from consortium.api.models.agent_template_models import (
    AgentTemplateReferenceModel,
)
from consortium.api.models.enums import State
from consortium.api.models.error_models import ErrorModel
from consortium.api.models.event_log_models import EventLogModel
from consortium.api.models.runnable_models import StatusModel

AgentGeneratorSort = Literal[
    "datetime_created",
    "-datetime_created",
    "name",
    "-name",
]
"""The order of a list of agent generators: a field, or `-field` for descending."""


class AgentGeneratorBuildStepStatusModel(BaseModel):
    """State and any error reported by one build step."""

    state: State
    error: ErrorModel | None


class AgentGeneratorBuildStepModel(BaseModel):
    """Timing and status of a single build step.

    `time_elapsed_in_seconds` is the duration of the most recent run. It is
    `None` until both start and stop times are available.
    """

    name: str
    description: str
    datetime_started: str | None
    datetime_stopped: str | None
    time_elapsed_in_seconds: float | None
    status: AgentGeneratorBuildStepStatusModel


class AgentGeneratorModel(BaseModel):
    """Generator snapshot with its template, parameters and per-step results."""

    agent_generator_id: str
    name: str
    description: str
    agent_type: str
    compatible_listener_types: list[str]
    parameters: dict[str, Any]
    status: StatusModel
    event_log: EventLogModel
    datetime_created: str
    agent_generator_build_steps: list[AgentGeneratorBuildStepModel]
    creating_agent_template: AgentTemplateReferenceModel
