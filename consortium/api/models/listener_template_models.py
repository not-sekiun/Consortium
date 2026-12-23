from pydantic import UUID4, BaseModel

from consortium.api.models.c2_type_models import ListenerTypeModel
from consortium.api.models.option_models import OptionModel


class ListenerTemplateModel(BaseModel):
    """Registered listener template and its option definitions, keyed by name.

    `validating_function` describes any documented checks across options.
    """

    listener_template_id: UUID4
    label: str
    name: str
    description: str
    version: str
    compatible_framework_version: str
    authors: list[str]
    listener_type: ListenerTypeModel
    options: dict[str, OptionModel]
    validating_function: None | str


class ListenerTemplateReferenceModel(BaseModel):
    """Identity of the template from which a listener was created."""

    listener_template_id: UUID4
    label: str
    name: str
