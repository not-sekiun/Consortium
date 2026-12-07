import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from rich.console import Console
from rich.text import Text

from consortium.cli.output import CLIUsageError, print_error, stdout_console
from consortium.cli.ui.theme import (
    CHECKED,
    HELP_BROWSER,
    HELP_CONFIRM,
    HELP_MULTI,
    HELP_SINGLE,
    MENU_STYLE,
    POINTER,
    UNCHECKED,
)


def is_interactive_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def require_interactive_tty(direct_command_hint: str) -> None:
    if not is_interactive_tty():
        raise CLIUsageError(
            f"Interactive input requires a terminal. {direct_command_hint}",
        )


def clamp_scroll_offset(index: int, offset: int, visible: int) -> int:
    index = max(0, index)
    offset = max(0, offset)
    visible = max(1, visible)
    if index < offset:
        return index
    if index >= offset + visible:
        return index - visible + 1
    return offset


def print_answer(message: str, answer: str, console: Console | None = None) -> None:
    target = stdout_console if console is None else console
    text = Text("? ", style="green")
    text.append(message, style="bold")
    text.append(f" {answer}", style="cyan")
    target.print(text)


def _run_menu(
    get_text: Callable[[], FormattedText],
    key_bindings: KeyBindings,
    height: int,
) -> Any:
    control = FormattedTextControl(get_text, focusable=True)
    application = Application(
        layout=Layout(
            HSplit(
                [
                    Window(
                        content=control,
                        height=height,
                        always_hide_cursor=True,
                        wrap_lines=False,
                    )
                ],
            ),
        ),
        key_bindings=key_bindings,
        style=MENU_STYLE,
        full_screen=False,
        erase_when_done=True,
        mouse_support=False,
    )
    try:
        return application.run()
    except EOFError, KeyboardInterrupt:
        return None


def _select(
    message: str,
    options: list[tuple[Any, str]],
    multiple: bool,
    preselect_all: bool,
    max_visible: int,
) -> Any:
    require_interactive_tty(
        direct_command_hint="Use a direct command with explicit arguments."
    )
    if not options:
        return [] if multiple else None
    index = 0
    offset = 0
    visible = min(max(1, max_visible), len(options))
    checked = set(range(len(options))) if preselect_all else set()
    bindings = KeyBindings()

    @bindings.add("up")
    @bindings.add("c-p")
    def move_up(event) -> None:
        nonlocal index
        index = (index - 1) % len(options)

    @bindings.add("down")
    @bindings.add("c-n")
    def move_down(event) -> None:
        nonlocal index
        index = (index + 1) % len(options)

    @bindings.add("space")
    def toggle(event) -> None:
        if multiple:
            checked.symmetric_difference_update({index})

    @bindings.add("enter")
    def accept(event) -> None:
        result = (
            [
                value
                for position, (value, _label) in enumerate(options)
                if position in checked
            ]
            if multiple
            else options[index][0]
        )
        event.app.exit(result=result)

    @bindings.add("escape")
    @bindings.add("c-c")
    def cancel(event) -> None:
        event.app.exit(result=None)

    def get_text() -> FormattedText:
        nonlocal offset
        offset = clamp_scroll_offset(index=index, offset=offset, visible=visible)
        fragments = [("class:question", f"? {message}\n")]
        for position in range(offset, min(offset + visible, len(options))):
            fragments.append(
                ("class:pointer", f"{POINTER if position == index else ' '} ")
            )
            if multiple:
                fragments.append(
                    (
                        "class:checked" if position in checked else "class:unchecked",
                        f"{CHECKED if position in checked else UNCHECKED} ",
                    )
                )
            fragments.append(
                (
                    "class:selected" if position == index else "class:option",
                    f"{options[position][1]}\n",
                )
            )
        fragments.append(("class:help", HELP_MULTI if multiple else HELP_SINGLE))
        return FormattedText(fragments)

    return _run_menu(get_text=get_text, key_bindings=bindings, height=visible + 2)


def select_one(
    message: str, options: list[tuple[Any, str]], max_visible: int = 15
) -> Any:
    return _select(
        message=message,
        options=options,
        multiple=False,
        preselect_all=False,
        max_visible=max_visible,
    )


def select_many(
    message: str,
    options: list[tuple[Any, str]],
    preselect_all: bool = False,
    max_visible: int = 15,
) -> list[Any] | None:
    return _select(
        message=message,
        options=options,
        multiple=True,
        preselect_all=preselect_all,
        max_visible=max_visible,
    )


def confirm(message: str, default: bool = True, danger: bool = False) -> bool | None:
    require_interactive_tty(
        direct_command_hint="Use a direct command with explicit arguments."
    )
    value = default
    bindings = KeyBindings()

    @bindings.add("left")
    @bindings.add("right")
    @bindings.add("tab")
    def toggle(event) -> None:
        nonlocal value
        value = not value

    @bindings.add("y")
    @bindings.add("Y")
    def yes(event) -> None:
        event.app.exit(result=True)

    @bindings.add("n")
    @bindings.add("N")
    def no(event) -> None:
        event.app.exit(result=False)

    @bindings.add("enter")
    def accept(event) -> None:
        event.app.exit(result=value)

    @bindings.add("escape")
    @bindings.add("c-c")
    def cancel(event) -> None:
        event.app.exit(result=None)

    def get_text() -> FormattedText:
        return FormattedText(
            [
                ("class:danger" if danger else "class:question", f"? {message}  "),
                (
                    "class:selected" if value else "class:option",
                    "[ Yes ]" if value else "  Yes  ",
                ),
                ("", " "),
                (
                    "class:option" if value else "class:selected",
                    "  No  " if value else "[ No ]",
                ),
                ("class:help", f"\n{HELP_CONFIRM}"),
            ]
        )

    return _run_menu(get_text=get_text, key_bindings=bindings, height=2)


def prompt_text(
    message: str,
    default: str = "",
    validator: Callable[[str], str | None] | None = None,
) -> str | None:
    require_interactive_tty(
        direct_command_hint="Pass the value as a direct command argument."
    )
    session = PromptSession()
    while True:
        try:
            value = session.prompt(
                FormattedText([("class:question", f"? {message} ")]),
                default=default,
                style=MENU_STYLE,
            )
        except EOFError, KeyboardInterrupt:
            return None
        error = validator(value) if validator is not None else None
        if error is None:
            return value
        print_error(message=error)


def prompt_password(message: str, confirm_password: bool = False) -> str | None:
    require_interactive_tty(
        direct_command_hint="Run this command in an interactive terminal."
    )
    session = PromptSession(is_password=True)
    while True:
        try:
            value = session.prompt(f"? {message} ", style=MENU_STYLE)
            if not confirm_password or value == session.prompt(
                "? Confirm password ", style=MENU_STYLE
            ):
                return value
        except EOFError, KeyboardInterrupt:
            return None
        print_error(message="Passwords do not match. Try again.")


@dataclass(frozen=True)
class BrowserItem:
    id: str
    label: str
    category: str = ""


@dataclass
class BrowserState:
    cursor_id: str | None = None
    selected_ids: set[str] = field(default_factory=set)
    search: str = ""
    category: str | None = None
    offset: int = 0

    def filtered_items(self, items: list[BrowserItem]) -> list[BrowserItem]:
        return [
            item
            for item in items
            if (self.category is None or item.category == self.category)
            and self.search.casefold() in item.label.casefold()
        ]

    def reconcile(self, items: list[BrowserItem]) -> list[BrowserItem]:
        self.selected_ids.intersection_update(item.id for item in items)
        filtered = self.filtered_items(items=items)
        if self.cursor_id not in {item.id for item in filtered}:
            self.cursor_id = filtered[0].id if filtered else None
            self.offset = 0
        return filtered


def run_list_browser(
    message: str,
    items: list[BrowserItem],
    state: BrowserState,
    max_visible: int = 15,
) -> tuple[str, str | None]:
    """Return (open/actions/refresh/back/cancel, item ID); reuse state after actions.

    Items contain display data only. The caller resolves IDs and refreshes items
    before reopening the browser with the same state.
    """
    require_interactive_tty(direct_command_hint="Use a direct list or details command.")
    visible = max(1, max_visible)
    categories = [
        None,
        *dict.fromkeys(item.category for item in items if item.category),
    ]
    bindings = KeyBindings()

    def move(delta: int) -> None:
        filtered = state.reconcile(items=items)
        if filtered:
            index = next(
                index
                for index, item in enumerate(filtered)
                if item.id == state.cursor_id
            )
            state.cursor_id = filtered[(index + delta) % len(filtered)].id

    @bindings.add("up")
    @bindings.add("c-p")
    def move_up(event) -> None:
        move(delta=-1)

    @bindings.add("down")
    @bindings.add("c-n")
    def move_down(event) -> None:
        move(delta=1)

    @bindings.add("space")
    def toggle(event) -> None:
        if state.cursor_id is not None:
            state.selected_ids.symmetric_difference_update({state.cursor_id})

    @bindings.add("tab")
    def switch_category(event) -> None:
        index = categories.index(state.category) if state.category in categories else -1
        state.category = categories[(index + 1) % len(categories)]
        state.reconcile(items=items)

    @bindings.add("enter")
    def open_item(event) -> None:
        if state.cursor_id is not None:
            event.app.exit(result=("open", state.cursor_id))

    @bindings.add("a")
    def actions(event) -> None:
        event.app.exit(result=("actions", state.cursor_id))

    @bindings.add("r")
    def refresh(event) -> None:
        event.app.exit(result=("refresh", state.cursor_id))

    @bindings.add("/")
    def search(event) -> None:
        event.app.exit(result=("search", None))

    @bindings.add("escape")
    def back(event) -> None:
        event.app.exit(result=("back", None))

    @bindings.add("c-c")
    def cancel(event) -> None:
        event.app.exit(result=("cancel", None))

    def get_text() -> FormattedText:
        filtered = state.reconcile(items=items)
        index = next(
            (
                index
                for index, item in enumerate(filtered)
                if item.id == state.cursor_id
            ),
            0,
        )
        state.offset = clamp_scroll_offset(
            index=index, offset=state.offset, visible=visible
        )
        fragments = [
            ("class:question", f"? {message}\n"),
            (
                "class:help",
                f"  Filter: {state.category if state.category is not None else 'all'}  Search: {state.search}\n",
            ),
        ]
        for item in filtered[state.offset : state.offset + visible]:
            current = item.id == state.cursor_id
            selected = item.id in state.selected_ids
            fragments.extend(
                [
                    ("class:pointer", f"{POINTER if current else ' '} "),
                    (
                        "class:checked" if selected else "class:unchecked",
                        f"{CHECKED if selected else UNCHECKED} ",
                    ),
                    (
                        "class:selected" if current else "class:option",
                        f"{item.label}\n",
                    ),
                ]
            )
        if not filtered:
            fragments.append(("class:help", "  No matching items.\n"))
        fragments.append(("class:help", HELP_BROWSER))
        return FormattedText(fragments)

    state.reconcile(items=items)
    while True:
        result = _run_menu(
            get_text=get_text,
            key_bindings=bindings,
            height=min(visible, max(1, len(items))) + 3,
        )
        if result is None:
            return ("cancel", None)
        if result[0] != "search":
            return result
        query = prompt_text(message="Search", default=state.search)
        if query is not None:
            state.search = query
            state.reconcile(items=items)
