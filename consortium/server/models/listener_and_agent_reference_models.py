from pydantic import BaseModel


# Used by artifacts to store persistent references on disk to the agent that produced
# them. Records the agent type by name only: the full descriptor belongs to the live
# agent type registry and can change independently of the artifact, so a snapshot of it
# written to disk would go stale. The name is the persistent identifier for an agent
# type regardless of how the type itself evolves.
class PersistentAgentReferenceModel(BaseModel):
    agent_id: str
    name: str
    agent_type: str
