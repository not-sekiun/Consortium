from pydantic import BaseModel

from consortium.api.models.c2_type_models import AgentTypeModel


class LiveAgentReferenceModel(BaseModel):
    """Agent identity and full type information as reported by a listener."""

    agent_id: str
    name: str
    agent_type: AgentTypeModel


class ListenerReferenceModel(BaseModel):
    """Current listener identity and type name embedded in an agent record."""

    listener_id: str
    name: str
    listener_type: str
