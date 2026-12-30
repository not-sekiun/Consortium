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
from consortium.client.ui.options.formatting import is_modified, values_equal


# Every change goes through here, as one step to undo however many options it changes.
def _apply_values(template: TemplateInUse, values: dict[str, Any]) -> None:
    replaced = {
        name: template.option_values[name]
        for name, value in values.items()
        if not values_equal(template.options[name], template.option_values[name], value)
    }
    if replaced:
        template.history.append(replaced)
    template.option_values.update(values)


def set_value(template: TemplateInUse, option_name: str, value: Any) -> None:
    option = template.options[option_name]
    before = template.option_values[option_name]
    _apply_values(template=template, values={option_name: value})
    print_change(option=option, before=before, after=value, action="Set")


def reset_value(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    before = template.option_values[option_name]
    value = copy.deepcopy(option.default_value)
    _apply_values(template=template, values={option_name: value})
    print_change(option=option, before=before, after=value, action="Reset")


def modified_option_names(template: TemplateInUse) -> list[str]:
    return sorted(
        name
        for name, option in template.options.items()
        if is_modified(option, template.option_values[name])
    )


def reset_values(template: TemplateInUse, option_names: list[str]) -> None:
    before = dict(template.option_values)
    values = {
        name: copy.deepcopy(template.options[name].default_value)
        for name in option_names
    }
    _apply_values(template=template, values=values)
    for name, value in values.items():
        print_change(
            option=template.options[name],
            before=before[name],
            after=value,
            action="Reset",
        )


def undo_change(template: TemplateInUse) -> None:
    if not template.history:
        print_info("There is no change to undo")
        return
    for name, value in template.history.pop().items():
        before = template.option_values[name]
        template.option_values[name] = value
        print_change(
            option=template.options[name],
            before=before,
            after=value,
            action="Restored",
        )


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
    _apply_values(template=template, values={option_name: value})
    print_change(option=option, before=before, after=value, action="Unset")


# Opens the editor of the option's type. Cancelling it, with Esc or Ctrl+C, changes
# nothing.
async def edit_value(template: TemplateInUse, option_name: str) -> None:
    option = template.options[option_name]
    editor = create_editor(option=option, value=template.option_values[option_name])
    value = await editor.run()
    if value is CANCELLED:
        return
    set_value(template=template, option_name=option_name, value=value)
