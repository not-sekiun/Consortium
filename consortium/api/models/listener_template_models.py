from typing import Literal

from pydantic import UUID4, BaseModel

from consortium.api.models.agent_template_models import (
    AgentTemplateReferenceModel,
)
from consortium.api.models.option_models import OptionModel

ListenerTemplateSort = Literal[
    "label",
    "-label",
    "name",
    "-name",
]
"""The order of a list of listener templates: a field, or `-field` for descending."""


class ListenerTemplateModel(BaseModel):
    """Registered listener template and its option definitions, keyed by name.

    `compatible_agent_templates` lists the currently loaded agent templates that
    declare `listener_type` compatible. `validating_function` describes any documented
    checks across options.
    """

    listener_template_id: UUID4
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: list[str]
    listener_type: str
    compatible_agent_templates: list[AgentTemplateReferenceModel]
    options: dict[str, OptionModel]
    validating_function: None | str


class ListenerTemplateReferenceModel(BaseModel):
    """Identity of the template from which a listener was created."""

    listener_template_id: UUID4
    label: str
    name: str
