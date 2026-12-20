from pydantic import BaseModel

from consortium.api.models.channel_models import ChannelSpecModel
from consortium.api.models.option_models import OptionModel


class MitreAttackTechniqueModel(BaseModel):
    mitre_attack_technique_id: str
    name: str
    description: str
    tactics: list[str]
    url: str
    platforms: list[str]


class ListenerTypeModel(BaseModel):
    name: str
    registered_compatible_agent_types: list[str]


class AgentCapabilityModel(BaseModel):
    name: str
    description: str
    authors: list[str]
    requires_admin: bool
    supported_oses: list[str]
    mitre_attack_techniques: list[MitreAttackTechniqueModel]
    options: dict[str, OptionModel]
    channels: dict[str, ChannelSpecModel]
    validating_function: str | None


class AgentTypeModel(BaseModel):
    name: str
    agent_capabilities: dict[str, AgentCapabilityModel]
