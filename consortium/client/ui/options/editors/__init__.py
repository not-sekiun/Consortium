from typing import Any

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    OptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.ui.options.editors.base import Picker
from consortium.client.ui.options.editors.choice import ChoiceEditor
from consortium.client.ui.options.editors.multi_choice import MultiChoiceEditor


# Whether the type of the option has an editor. A type without one has its value set by
# naming it on the command line.
def has_editor(option: OptionModel) -> bool:
    return isinstance(
        option, ChoiceValueOptionModel | ToggleableChoicesValueOptionModel
    )


def create_editor(option: OptionModel, value: Any) -> Picker[Any] | None:
    match option:
        case ChoiceValueOptionModel():
            return ChoiceEditor(option=option, value=value)
        case ToggleableChoicesValueOptionModel():
            return MultiChoiceEditor(option=option, value=value)
        case _:
            return None
