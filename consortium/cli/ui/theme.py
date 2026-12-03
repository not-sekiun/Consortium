from prompt_toolkit.styles import Style

POINTER = ">"
CHECKED = "[x]"
UNCHECKED = "[ ]"
HELP_SINGLE = "  (up/down to move, enter to select, ctrl-c to cancel)"
HELP_MULTI = "  (up/down to move, space to toggle, enter to confirm)"
HELP_CONFIRM = "  (left/right or y/n to change, enter to confirm)"
HELP_BROWSER = (
    "  (up/down move, enter open, space select, / search, tab filter, "
    "a actions, r refresh, esc back, ctrl-c cancel)"
)

MENU_STYLE = Style.from_dict(
    {
        "qmark": "ansicyan bold",
        "qtext": "bold",
        "question": "bold",
        "pointer": "ansicyan bold",
        "selected": "ansicyan bold",
        "option": "",
        "checked": "ansigreen bold",
        "unchecked": "",
        "help": "ansibrightblack",
        "enabled": "ansigreen bold",
        "disabled": "ansired bold",
        "invalid": "ansired bold",
        "tracked": "ansigreen bold",
        "missing": "ansired bold",
        "untracked": "ansiyellow bold",
        "danger": "ansired bold",
    },
)


def component_status_badge(enabled: bool, valid: bool = True) -> tuple[str, str]:
    status = "invalid" if not valid else "enabled" if enabled else "disabled"
    return (f"class:{status}", f"[{status}]")


def repository_status_badge(tracked: bool, exists: bool = True) -> tuple[str, str]:
    status = "untracked" if not tracked else "tracked" if exists else "missing"
    return (f"class:{status}", f"[{status}]")
