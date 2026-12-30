from typing import Literal

from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent

from consortium.client.models.template_models import TemplateInUse
from consortium.client.ui.console import console
from consortium.client.ui.options.changes import (
    edit_value,
    reset_value,
    unset_value,
)
from consortium.client.ui.options.editors.base import (
    CANCELLED,
    Cell,
    Fragments,
    Hint,
    Picker,
    PickerItem,
)
from consortium.client.ui.options.formatting import (
    OptionStatus,
    format_value,
    is_missing,
    option_status,
    option_type_label,
    sorted_option_names,
)

type BrowserAction = Literal["edit", "reset", "unset"]

_STATUS_STYLES = {
    OptionStatus.MISSING: "ansired",
    OptionStatus.MODIFIED: "ansiyellow",
    OptionStatus.DEFAULT: "ansibrightblack",
    OptionStatus.OPTIONAL: "ansibrightblack",
}
_STATUS_PREFIXES = {OptionStatus.MISSING: "! ", OptionStatus.MODIFIED: "* "}


# The options of a template as a list to move through, search and pick from.
class OptionBrowser(Picker[tuple[BrowserAction, str]]):
    def __init__(self, template: TemplateInUse, query: str, focus_name: str | None):
        self._template = template
        items = []
        for name in sorted_option_names(template):
            option = template.options[name]
            value = template.option_values[name]
            status = option_status(option, value)
            items.append(
                PickerItem(
                    value=name,
                    label=name,
                    cells=(
                        Cell(format_value(option, value), _STATUS_STYLES[status]),
                        Cell(
                            option_type_label(option),
                            _STATUS_STYLES[OptionStatus.DEFAULT],
                        ),
                    ),
                )
            )
        names = [item.value for item in items]
        super().__init__(
            title="Edit options",
            description="",
            items=items,
            focus=names.index(focus_name) if focus_name in names else 0,
            query=query,
        )

    def _status_of(self, item: PickerItem) -> OptionStatus:
        return option_status(
            self._template.options[item.value], self._template.option_values[item.value]
        )

    def status(self) -> str:
        missing = sum(
            is_missing(option, self._template.option_values[name])
            for name, option in self._template.options.items()
        )
        return (
            f"{missing} missing required" if missing else f"{len(self.items)} options"
        )

    def row_prefix(self, item: PickerItem) -> str:
        return _STATUS_PREFIXES.get(self._status_of(item), "  ")

    def detail_lines(self, item: PickerItem | None) -> Fragments:
        if item is None:
            return []
        option = self._template.options[item.value]
        lines: Fragments = [("bold", item.label)]
        if option.description:
            lines.append(("ansibrightblack", option.description))
        lines.append(("", ""))
        lines.append(("", f"Default  {format_value(option, option.default_value)}"))
        lines.append(
            (
                "",
                f"Current  {format_value(option, self._template.option_values[item.value])}",
            )
        )
        return lines

    def hints(self) -> list[list[Hint]]:
        return [
            [
                (console.symbols.navigate, "Navigate"),
                ("Enter", "Edit"),
                ("Type", "Search"),
            ],
            [("Ctrl+R", "Reset"), ("Ctrl+X", "Unset"), ("Esc", "Close")],
        ]

    def accept(self, item: PickerItem | None) -> tuple[BrowserAction, str]:
        assert item is not None
        return "edit", item.value

    def add_bindings(self, bindings: KeyBindings) -> None:
        @bindings.add("c-r")
        def reset(event: KeyPressEvent) -> None:
            item = self.focused_item()
            if item is not None:
                event.app.exit(result=("reset", item.value))

        @bindings.add("c-x")
        def unset(event: KeyPressEvent) -> None:
            item = self.focused_item()
            if item is not None:
                event.app.exit(result=("unset", item.value))


# Stays open after each edit, on the same option and with the same search, until the
# user closes it.
async def browse_options(template: TemplateInUse) -> None:
    query = ""
    focus_name: str | None = None
    while True:
        browser = OptionBrowser(template=template, query=query, focus_name=focus_name)
        result = await browser.run()
        query = browser.query
        focused = browser.focused_item()
        focus_name = None if focused is None else focused.value
        if result is CANCELLED:
            return
        action, option_name = result
        match action:
            case "edit":
                await edit_value(template=template, option_name=option_name)
            case "reset":
                reset_value(template=template, option_name=option_name)
            case "unset":
                unset_value(template=template, option_name=option_name)
