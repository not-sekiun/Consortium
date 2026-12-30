from pydantic import BaseModel


class AgentReferenceModel(BaseModel):
    """Identity and type name of a currently registered agent."""

    agent_id: str
    name: str
    agent_type: str


class ListenerReferenceModel(BaseModel):
    """Current listener identity and type name embedded in an agent record."""

    listener_id: str
    name: str
    listener_type: str
