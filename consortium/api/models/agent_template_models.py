from pydantic import UUID4, BaseModel

from consortium.api.models.c2_type_models import AgentTypeModel
from consortium.api.models.option_models import OptionModel


class AgentTemplateModel(BaseModel):
    agent_template_id: UUID4
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: list[str]
    agent_type: AgentTypeModel
    compatible_listener_types: list[str]
    options: dict[str, OptionModel]
    validating_function: None | str


class LiveAgentTemplateReferenceModel(BaseModel):
    agent_template_id: UUID4
    label: str
    name: str
