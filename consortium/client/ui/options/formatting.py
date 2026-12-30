from collections.abc import Iterable
from enum import Enum
from typing import Any

from consortium.api.models.option_models import (
    ChoiceValueOptionModel,
    DictionaryValueOptionModel,
    ListValueOptionModel,
    OptionModel,
    SingleValueOptionModel,
    ToggleableChoicesValueOptionModel,
)
from consortium.client.models.template_models import TemplateInUse
from consortium.client.ui.console import console

UNSET = "<unset>"
EMPTY = "Empty"
# How much of a value a table cell or a picker row shows before it is cut off.
_VALUE_WIDTH = 40
_VALUE_TYPE_LABELS = {
    "str": "String",
    "int": "Integer",
    "float": "Float",
    "bool": "Boolean",
}
# How many added or removed elements a change summary lists before it counts the rest.
_DIFF_ELEMENT_LIMIT = 6


class OptionStatus(Enum):
    MISSING = "Missing"
    MODIFIED = "Modified"
    DEFAULT = "Default"
    OPTIONAL = "Optional"


def value_type_label(value_type: str | None) -> str:
    return "Value" if value_type is None else _VALUE_TYPE_LABELS[value_type]


def option_type_label(option: OptionModel) -> str:
    match option:
        case SingleValueOptionModel():
            return value_type_label(option.value_type)
        case ChoiceValueOptionModel():
            return "Choice"
        case ToggleableChoicesValueOptionModel():
            return "Multi-choice"
        case ListValueOptionModel():
            return "List"
        case DictionaryValueOptionModel():
            return "Dictionary"
        case _:
            raise AssertionError(f"Unhandled option type '{option.option_type}'")


def is_boolean(option: OptionModel) -> bool:
    return isinstance(option, SingleValueOptionModel) and option.value_type == "bool"


def truncate(text: str, width: int = _VALUE_WIDTH) -> str:
    if len(text) <= width:
        return text
    return text[: width - 1] + console.symbols.ellipsis


def format_primitive(value: Any) -> str:
    if value is None:
        return UNSET
    if isinstance(value, bool):
        return "True" if value else "False"
    if value == "":
        return '""'
    return str(value)


def enabled_choices(value: dict[str, bool] | None) -> set[str]:
    if value is None:
        return set()
    return {choice for choice, enabled in value.items() if enabled}


def pluralize(count: int, singular: str, plural: str) -> str:
    return f"{count} {singular if count == 1 else plural}"


# A value as one short cell of a table, without its constraints or its description.
def format_value(option: OptionModel, value: Any) -> str:
    if value is None:
        return UNSET
    match option:
        case ToggleableChoicesValueOptionModel():
            enabled = len(enabled_choices(value))
            return f"{enabled} of {len(option.available_values)} enabled"
        case ListValueOptionModel():
            if not value:
                return EMPTY
            elements = ", ".join(format_primitive(element) for element in value)
            summary = pluralize(len(value), "item", "items")
            return truncate(f"{summary} {console.symbols.separator} {elements}")
        case DictionaryValueOptionModel():
            return pluralize(len(value), "entry", "entries") if value else EMPTY
        case _:
            return truncate(format_primitive(value))


def is_missing(option: OptionModel, value: Any) -> bool:
    return option.required and value is None


# Python takes True, 1 and 1.0 for equal, while the server tells them apart. Only an
# option of floats takes a whole number as well.
def _same_value(left: Any, right: Any, value_type: str | None) -> bool:
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_value(left=one, right=other, value_type=value_type)
            for one, other in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            _same_value(left=left[key], right=right[key], value_type=value_type)
            for key in left
        )
    if left != right:
        return False
    if value_type == "float" and not isinstance(left, bool):
        return not isinstance(right, bool)
    return type(left) is type(right)


# Whether two values of an option mean the same thing. A toggleable option may keep a
# sparse default without the choices that are off.
def values_equal(option: OptionModel, left: Any, right: Any) -> bool:
    if isinstance(option, ToggleableChoicesValueOptionModel):
        if left is None or right is None:
            return left is None and right is None
        return enabled_choices(left) == enabled_choices(right)
    if isinstance(option, ChoiceValueOptionModel):
        return _same_value(left=left, right=right, value_type=None)
    return _same_value(left=left, right=right, value_type=option.value_type)


def is_modified(option: OptionModel, value: Any) -> bool:
    return not values_equal(option, value, option.default_value)


def option_status(option: OptionModel, value: Any) -> OptionStatus:
    if is_missing(option, value):
        return OptionStatus.MISSING
    if is_modified(option, value):
        return OptionStatus.MODIFIED
    if value is None:
        return OptionStatus.OPTIONAL
    return OptionStatus.DEFAULT


# What still needs a value comes first, then the options in the order of their names.
def sorted_option_names(template: TemplateInUse) -> list[str]:
    return sorted(
        template.options,
        key=lambda name: (
            not is_missing(template.options[name], template.option_values[name]),
            name,
        ),
    )


# Numbers in numeric order, everything else in the order a person scanning a list
# expects.
def sort_choices(choices: Iterable[Any]) -> list[Any]:
    choices = list(choices)
    if all(
        isinstance(choice, int | float) and not isinstance(choice, bool)
        for choice in choices
    ):
        return sorted(choices)
    return sorted(choices, key=lambda choice: (str(choice).casefold(), str(choice)))


def _list_elements(elements: list[str]) -> str:
    shown = elements[:_DIFF_ELEMENT_LIMIT]
    hidden = len(elements) - len(shown)
    text = ", ".join(shown)
    return f"{text}, and {hidden} more" if hidden else text


# What a collection gained and lost, one line each, for the summary of a change.
def format_difference(option: OptionModel, before: Any, after: Any) -> list[str]:
    added: list[str]
    removed: list[str]
    match option:
        case ToggleableChoicesValueOptionModel():
            before_enabled = enabled_choices(before)
            after_enabled = enabled_choices(after)
            added = sorted(after_enabled - before_enabled)
            removed = sorted(before_enabled - after_enabled)
        case ListValueOptionModel():
            remaining = list(before or [])
            added = []
            for element in after or []:
                if element in remaining:
                    remaining.remove(element)
                else:
                    added.append(format_primitive(element))
            removed = [format_primitive(element) for element in remaining]
        case DictionaryValueOptionModel():
            before_entries = before or {}
            after_entries = after or {}
            added = [
                f"{key}={format_primitive(value)}"
                for key, value in after_entries.items()
                if key not in before_entries
            ]
            removed = [key for key in before_entries if key not in after_entries]
            changed = [
                f"{key}: {format_primitive(before_entries[key])} "
                f"{console.symbols.arrow} {format_primitive(value)}"
                for key, value in after_entries.items()
                if key in before_entries and before_entries[key] != value
            ]
            lines = _difference_lines(added=added, removed=removed)
            lines.extend(f"~ {entry}" for entry in changed)
            return lines
        case _:
            return []
    return _difference_lines(added=added, removed=removed)


def _difference_lines(added: list[str], removed: list[str]) -> list[str]:
    lines = []
    if added:
        lines.append(f"+ {_list_elements(added)}")
    if removed:
        lines.append(f"- {_list_elements(removed)}")
    return lines


# The one line a change leads with: the old and the new value in the shortest form that
# still tells them apart.
def format_transition(option: OptionModel, before: Any, after: Any) -> str:
    arrow = console.symbols.arrow
    match option:
        case ToggleableChoicesValueOptionModel():
            total = len(option.available_values)
            return (
                f"{len(enabled_choices(before))}/{total} {arrow} "
                f"{len(enabled_choices(after))}/{total} enabled"
            )
        case ListValueOptionModel():
            return (
                f"{len(before or [])} {arrow} "
                f"{pluralize(len(after or []), 'item', 'items')}"
            )
        case DictionaryValueOptionModel():
            return (
                f"{len(before or {})} {arrow} "
                f"{pluralize(len(after or {}), 'entry', 'entries')}"
            )
        case _:
            return (
                f"{format_value(option, before)} {arrow} {format_value(option, after)}"
            )
