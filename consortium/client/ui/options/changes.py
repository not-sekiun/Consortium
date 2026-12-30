import copy
from typing import Any

from consortium.api.models.option_models import (
    DictionaryValueOptionModel,
    ListValueOptionModel,
    OptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.ui.messages import print_error, print_info
from consortium.client.ui.options.editors import create_editor
from consortium.client.ui.options.editors.base import CANCELLED
from consortium.client.ui.options.feedback import print_change
from consortium.client.ui.options.formatting import option_type_label


def set_value(template: TemplateInUse, option_name: str, value: Any) -> None:
    option = template.options[option_name]
    before = template.option_values[option_name]
    template.option_values[option_name] = value
    print_change(option=option, before=before, after=value, action="Set")


def reset_value(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    before = template.option_values[option_name]
    value = copy.deepcopy(option.default_value)
    template.option_values[option_name] = value
    print_change(option=option, before=before, after=value, action="Reset")


def _unset_value(option: OptionModel) -> Any:
    if isinstance(option, ListValueOptionModel):
        return []
    if isinstance(option, DictionaryValueOptionModel):
        return {}
    return None


def unset_value(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    if isinstance(option, ToggleableChoicesValueOptionModel):
        print_error(
            f"Option '{option_name}' is of option type '{option.option_type}' which "
            "cannot be unset"
        )
        return
    before = template.option_values[option_name]
    value = _unset_value(option)
    template.option_values[option_name] = value
    print_change(option=option, before=before, after=value, action="Unset")


# Opens the editor of the option's type. Cancelling it, with Esc or Ctrl+C, changes
# nothing.
async def edit_value(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    editor = create_editor(option=option, value=template.option_values[option_name])
    if editor is None:
        print_info(
            f"'{option_name}' is a {option_type_label(option)} option, which has no "
            f"interactive editor yet. Set it with: set {option_name} <value>"
        )
        return
    value = await editor.run()
    if value is CANCELLED:
        return
    set_value(template=template, option_name=option_name, value=value)
