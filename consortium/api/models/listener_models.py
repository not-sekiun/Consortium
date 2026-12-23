from typing import Any

from pydantic import BaseModel

from consortium.api.models.c2_type_models import ListenerTypeModel
from consortium.api.models.event_log_models import EventLogModel
from consortium.api.models.listener_and_agent_reference_models import (
    LiveAgentReferenceModel,
)
from consortium.api.models.listener_template_models import (
    ListenerTemplateReferenceModel,
)
from consortium.api.models.runnable_models import StatusModel


class ListenerModel(BaseModel):
    """Listener snapshot with its template, current parameters and connected agents."""

    listener_id: str
    name: str
    description: str
    endpoint: str
    listener_type: ListenerTypeModel
    parameters: dict[str, Any]
    status: StatusModel
    event_log: EventLogModel
    datetime_created: str
    connected_agents: list[LiveAgentReferenceModel]
    creating_listener_template: ListenerTemplateReferenceModel
