from typing import Any

from consortium.api.models.option_models import ChoiceValueOptionModel
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.options.editors.base import (
    Cell,
    Hint,
    Picker,
    PickerItem,
)
from consortium.client.ui.options.formatting import format_primitive, sort_choices

_TAG_STYLE = "ansibrightblack"


# A radio list of the values a choice option accepts, focused on the current one.
class ChoiceEditor(Picker[Any]):
    def __init__(self, option: ChoiceValueOptionModel, value: Any):
        choices = sort_choices(option.available_values)
        items = []
        for choice in choices:
            tags = []
            if value is not None and choice == value:
                tags.append("current")
            if option.default_value is not None and choice == option.default_value:
                tags.append("default")
            items.append(
                PickerItem(
                    value=choice,
                    label=format_primitive(choice),
                    cells=(
                        Cell(f" {console.symbols.separator} ".join(tags), _TAG_STYLE),
                    ),
                )
            )
        focused = value if value in choices else option.default_value
        super().__init__(
            title=format_snake_case_to_title(option.name),
            description=option.description,
            items=items,
            focus=choices.index(focused) if focused in choices else 0,
        )

    def status(self) -> str:
        return ""

    def row_prefix(self, item: PickerItem) -> str:
        symbols = console.symbols
        chosen = item is self.items[self.focus]
        return (symbols.selected if chosen else symbols.unselected) + " "

    def hints(self) -> list[list[Hint]]:
        return [
            [
                (console.symbols.navigate, "Navigate"),
                ("Type", "Filter"),
                ("Enter", "Select"),
                ("Esc", "Cancel"),
            ]
        ]

    def accept(self, item: PickerItem | None) -> Any:
        assert item is not None
        return item.value
