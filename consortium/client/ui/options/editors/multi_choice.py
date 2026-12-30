from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent

from consortium.api.models.option_models import ToggleableChoicesValueOptionModel
from consortium.client.ui.console import console
from consortium.client.ui.formatters import format_snake_case_to_title
from consortium.client.ui.options.editors.base import Hint, Picker, PickerItem
from consortium.client.ui.options.formatting import enabled_choices, sort_choices

_ENABLED_STYLE = "ansigreen"


# Checkboxes for the choices of a toggleable choices option. Nothing changes until Enter
# applies the whole draft.
class MultiChoiceEditor(Picker[dict[str, bool]]):
    def __init__(
        self,
        option: ToggleableChoicesValueOptionModel,
        value: dict[str, bool] | None,
    ):
        self._option = option
        self._draft = enabled_choices(value)
        super().__init__(
            title=format_snake_case_to_title(option.name),
            description=option.description,
            items=[
                PickerItem(value=choice, label=choice)
                for choice in sort_choices(option.available_values)
            ],
            focus=0,
        )

    def status(self) -> str:
        status = f"{len(self._draft)}/{len(self.items)} enabled"
        if self.query:
            status += f" {console.symbols.separator} {len(self.visible())} shown"
        return status

    def row_prefix(self, item: PickerItem) -> str:
        symbols = console.symbols
        return (
            symbols.checked if item.value in self._draft else symbols.unchecked
        ) + " "

    def row_style(self, item: PickerItem) -> str:
        return _ENABLED_STYLE if item.value in self._draft else ""

    def hints(self) -> list[list[Hint]]:
        lines = [
            [
                (console.symbols.navigate, "Navigate"),
                ("Space", "Toggle"),
                ("Type", "Search"),
            ],
            [
                ("Ctrl+A", "All"),
                ("Ctrl+N", "None"),
                ("Tab", "Invert"),
                ("Ctrl+R", "Defaults"),
            ],
        ]
        if self.query:
            lines.append(
                [("All, None, Invert", f"apply to the {len(self.visible())} shown")]
            )
        lines.append([("Enter", "Apply"), ("Esc", "Cancel")])
        return lines

    # The whole draft is applied, whatever the search shows.
    def can_accept(self, item: PickerItem | None) -> bool:
        return True

    def accept(self, item: PickerItem | None) -> dict[str, bool]:
        return {
            choice: choice in self._draft for choice in self._option.available_values
        }

    def _shown_choices(self) -> set[str]:
        return {self.items[index].value for index in self.visible()}

    def add_bindings(self, bindings: KeyBindings) -> None:
        @bindings.add(" ")
        def toggle(event: KeyPressEvent) -> None:
            item = self.focused_item()
            if item is not None:
                self._draft.symmetric_difference_update([item.value])

        @bindings.add("c-a")
        @bindings.add("f2")
        def select_all(event: KeyPressEvent) -> None:
            self._draft.update(self._shown_choices())

        @bindings.add("c-n")
        @bindings.add("f3")
        def select_none(event: KeyPressEvent) -> None:
            self._draft.difference_update(self._shown_choices())

        @bindings.add("tab")
        @bindings.add("f4")
        def invert(event: KeyPressEvent) -> None:
            self._draft.symmetric_difference_update(self._shown_choices())

        # Defaults are restored for every choice, since restoring only the shown ones
        # would leave a draft that is neither the old value nor the default.
        @bindings.add("c-r")
        @bindings.add("f5")
        def restore_defaults(event: KeyPressEvent) -> None:
            self._draft = enabled_choices(self._option.default_value)
