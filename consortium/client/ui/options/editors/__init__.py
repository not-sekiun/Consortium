from typing import Any

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    OptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.options.editors.base import Editor
from consortium.client.ui.options.editors.boolean import BooleanEditor
from consortium.client.ui.options.editors.choice import ChoiceEditor
from consortium.client.ui.options.editors.dictionary import DictionaryEditor
from consortium.client.ui.options.editors.list import ListEditor
from consortium.client.ui.options.editors.multi_choice import MultiChoiceEditor
from consortium.client.ui.options.editors.scalar import ScalarEditor
from consortium.client.ui.options.editors.validation import value_rules
from consortium.client.ui.options.formatting import is_boolean


def create_editor(option: OptionModel, value: Any) -> Editor[Any]:
    match option:
        case SingleValueOptionModel() if is_boolean(option):
            return BooleanEditor(option=option, value=value)
        case SingleValueOptionModel():
            return ScalarEditor(
                title=format_snake_case_to_title(option.name),
                description=option.description,
                label="Value",
                rules=value_rules(option),
                value=value,
                taken=(),
            )
        case ChoiceValueOptionModel():
            return ChoiceEditor(option=option, value=value)
        case ToggleableChoicesValueOptionModel():
            return MultiChoiceEditor(option=option, value=value)
        case ListValueOptionModel():
            return ListEditor(option=option, value=value)
        case DictionaryValueOptionModel():
            return DictionaryEditor(option=option, value=value)
        case _:
            raise AssertionError(f"Unhandled option type '{option.option_type}'")
