from pydantic import BaseModel


class LiveAgentReferenceModel(BaseModel):
    """Agent identity and type name as reported by a listener."""

    agent_id: str
    name: str
    agent_type: str


class ListenerReferenceModel(BaseModel):
    """Current listener identity and type name embedded in an agent record."""

    listener_id: str
    name: str
    listener_type: str
