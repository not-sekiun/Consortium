from typing import Any, Literal

from pydantic import BaseModel

from consortium.api.models.agent_template_models import (
    AgentTemplateReferenceModel,
)
from consortium.api.models.event_log_models import EventLogModel
from consortium.api.models.listener_and_agent_reference_models import (
    AgentReferenceModel,
)
from consortium.api.models.listener_template_models import (
    ListenerTemplateReferenceModel,
)
from consortium.api.models.runnable_models import StatusModel

ListenerSort = Literal[
    "datetime_created",
    "-datetime_created",
    "name",
    "-name",
]
"""The order of a list of listeners: a field, or `-field` for descending."""


class ListenerModel(BaseModel):
    """Listener snapshot with its template, current parameters and connected agents.

    `compatible_agent_templates` lists the currently loaded agent templates that
    declare `listener_type` compatible.
    """

    listener_id: str
    name: str
    description: str
    endpoint: str
    listener_type: str
    compatible_agent_templates: list[AgentTemplateReferenceModel]
    parameters: dict[str, Any]
    status: StatusModel
    event_log: EventLogModel
    datetime_created: str
    connected_agents: list[AgentReferenceModel]
    creating_listener_template: ListenerTemplateReferenceModel
