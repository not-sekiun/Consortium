import os

from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.styles import Style

from consortium.api.models.terminal_text import escape_message
from consortium.cli.output import STATUS_COLORS

POINTER = ">"
CHECKED = "[x]"
UNCHECKED = "[ ]"
HELP_SINGLE = (("Up/Down", "move"), ("Enter", "select"), ("Esc", "cancel"))
HELP_MULTI = (
    ("Up/Down", "move"),
    ("Space", "toggle"),
    ("Enter", "confirm"),
    ("Esc", "cancel"),
)
HELP_CONFIRM = (("Y/N", "choose"), ("Enter", "confirm"), ("Esc", "cancel"))
HELP_BROWSER = (
    ("Up/Down", "move"),
    ("Enter", "open"),
    ("Space", "select"),
    ("/", "search"),
    ("Tab", "filter"),
    ("a", "actions"),
    ("r", "refresh"),
    ("Esc", "back"),
    ("Ctrl-C", "cancel"),
)

MENU_STYLE = Style.from_dict(
    {
        "accent": "ansicyan bold",
        "question": "bold",
        "selected": "ansicyan reverse bold",
        "checked": "ansigreen bold",
        "muted": "dim",
        "key": "ansicyan",
        "danger": "ansired bold",
        "destructive": "ansired reverse bold",
        **{state: f"ansi{color}" for state, color in STATUS_COLORS.items()},
    },
)
PLAIN_STYLE = Style.from_dict({"selected": "reverse", "destructive": "reverse"})


def menu_style() -> Style:
    return PLAIN_STYLE if os.environ.get("NO_COLOR") else MENU_STYLE


def question(message: str, *, danger: bool = False) -> FormattedText:
    return FormattedText(
        [
            ("class:danger" if danger else "class:accent", "! " if danger else "? "),
            (
                "class:danger" if danger else "class:question",
                escape_message(message) + " ",
            ),
        ]
    )


def shortcuts(keys: tuple[tuple[str, str], ...], width: int) -> FormattedText:
    # Wrap between shortcuts so a key always stays with its description.
    result = FormattedText()
    column = 0
    for key, action in keys:
        length = len(key) + 1 + len(action)
        if column and column + 3 + length > width:
            result.append(("", "\n"))
            column = 0
        gap = "   " if column else "  "
        result.extend([("", gap), ("class:key", key), ("class:muted", " " + action)])
        column += len(gap) + length
    return result
