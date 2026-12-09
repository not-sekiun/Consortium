from pydantic import BaseModel


# Used by payloads to store persistent references on disk to the agent template that
# generated them. Omits `agent_template_id` because that can vary on restart. `label` is
# the persistent identifier for agent templates regardless of their ID
class PersistentAgentTemplateReferenceModel(BaseModel):
    label: str
    name: str
