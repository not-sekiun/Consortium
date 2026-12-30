import difflib
from collections.abc import Iterable
from typing import Literal

from rich.text import Text

from consortium.api.models.option_models import OptionModel
from consortium.client.ui.console import console
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.options.formatting import (
    format_difference,
    format_transition,
    format_value,
    values_equal,
)
from consortium.terminal.text import escape_message

_DIFFERENCE_STYLES = {"+": "green", "-": "red", "~": "yellow"}


# `[+] Set 'limit': 100 -> 250`, with what a collection gained and lost underneath.
def print_change(
    option: OptionModel,
    before: object,
    after: object,
    action: Literal["Set", "Reset", "Unset", "Restored"] = "Set",
) -> None:
    name = Text.assemble("'", (option.name, "cyan"), "'")
    if values_equal(option, before, after):
        shown = escape_message(format_value(option, after))
        print_info(Text.assemble(name, f" is already {shown}"))
        return
    summary = Text.assemble(
        f"{action} ",
        name,
        ": ",
        # Keeps the later lines of a value from passing for messages of their own.
        escape_message(format_transition(option, before, after)),
    )
    if action == "Reset":
        summary.append(" (default)", style="bright_black")
    print_success(summary)
    for line in format_difference(option, before, after):
        console.print(
            Text.assemble(
                "    ",
                (line[0], _DIFFERENCE_STYLES[line[0]]),
                escape_message(line[1:]),
            )
        )


def print_unknown_option(
    template_kind: str, option_name: str, option_names: Iterable[str]
) -> None:
    print_error(f"{template_kind.capitalize()} option not found: '{option_name}'")
    close_matches = difflib.get_close_matches(option_name, option_names, n=1)
    if close_matches:
        console.print(
            Text(f"    Did you mean '{close_matches[0]}'?", style="bright_black")
        )
