from pydantic import BaseModel


# Used by artifacts to store persistent references on disk to the agent that produced
# them. The handler's capabilities can change independently of the artifact.
class PersistentAgentReferenceModel(BaseModel):
    agent_id: str
    name: str
    agent_type: str
