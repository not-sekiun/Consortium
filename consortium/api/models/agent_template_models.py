from pydantic import UUID4, BaseModel

from consortium.api.models.c2_type_models import AgentTypeModel
from consortium.api.models.option_models import OptionModel


class AgentTemplateModel(BaseModel):
    """Registered agent template and its option definitions, keyed by name.

    `validating_function` describes any documented checks across options.
    """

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
    """Identity of the currently loaded template associated with a generator."""

    agent_template_id: UUID4
    label: str
    name: str
