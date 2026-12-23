from pydantic import BaseModel

from consortium.api.models.enums import OpSecLevel
from consortium.api.models.option_models import OptionModel


class MitreAttackTechniqueModel(BaseModel):
    """MITRE ATT&CK technique metadata associated with a capability."""

    mitre_attack_technique_id: str
    name: str
    description: str
    tactics: list[str]
    url: str
    platforms: list[str]


class OpSecLevelModel(BaseModel):
    """Declared rating for a capability and an optional explanation."""

    level: OpSecLevel
    description: str
    reason: str | None


class ListenerTypeModel(BaseModel):
    """Listener type and names of compatible agent types registered on the server."""

    name: str
    registered_compatible_agent_types: list[str]


class AgentCapabilityModel(BaseModel):
    """Capability metadata and option definitions keyed by option name."""

    name: str
    description: str
    authors: list[str]
    requires_admin: bool
    supported_oses: list[str]
    mitre_attack_techniques: list[MitreAttackTechniqueModel]
    opsec_level: OpSecLevelModel | None
    options: dict[str, OptionModel]
    validating_function: str | None


class AgentTypeModel(BaseModel):
    """Agent type and its capabilities keyed by name."""

    name: str
    agent_capabilities: dict[str, AgentCapabilityModel]
