from typing import Literal

from pydantic import UUID4, BaseModel

from consortium.api.models.option_models import OptionModel

AgentTemplateSort = Literal[
    "label",
    "-label",
    "name",
    "-name",
]
"""The order of a list of agent templates: a field, or `-field` for descending."""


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
    agent_type: str
    compatible_listener_types: list[str]
    options: dict[str, OptionModel]
    validating_function: None | str


class AgentTemplateReferenceModel(BaseModel):
    """Identity of a currently loaded agent template."""

    agent_template_id: UUID4
    label: str
    name: str
