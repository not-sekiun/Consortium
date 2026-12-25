import os
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from prompt_toolkit import PromptSession
from prompt_toolkit.application import Application, get_app
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.layout import HSplit, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from rich.cells import cell_len, set_cell_size, split_text
from rich.console import Console
from rich.text import Text

from consortium.api.models.terminal_text import escape_text
from consortium.cli.output import CLIUsageError, print_error, stdout_console
from consortium.cli.ui.theme import (
    CHECKED,
    HELP_BROWSER,
    HELP_CONFIRM,
    HELP_MULTI,
    HELP_SINGLE,
    POINTER,
    UNCHECKED,
    menu_style,
    question,
    shortcuts,
)


def is_interactive_tty() -> bool:
    return (
        sys.stdin.isatty()
        and sys.stdout.isatty()
        and os.environ.get("TERM", "").lower() not in {"dumb", "unknown"}
    )


def require_interactive_tty(direct_command_hint: str) -> None:
    if not is_interactive_tty():
        raise CLIUsageError(
            f"Interactive input requires a terminal with cursor controls. {direct_command_hint}",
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
    text = Text().append("> ", style="bold cyan")
    text.append(message, style="bold")
    text.append(f" {answer}", style="cyan")
    target.print(text)


def _run_menu(
    get_text: Callable[[], FormattedText],
    key_bindings: KeyBindings,
    *,
    wrap_lines: bool = False,
) -> Any:
    control = FormattedTextControl(get_text, focusable=True)
    application = Application(
        layout=Layout(
            HSplit(
                [
                    Window(
                        content=control,
                        dont_extend_height=True,
                        always_hide_cursor=True,
                        wrap_lines=wrap_lines,
                    )
                ],
            ),
        ),
        key_bindings=key_bindings,
        style=menu_style(),
        full_screen=False,
        erase_when_done=True,
        mouse_support=False,
    )
    try:
        return application.run()
    except EOFError, KeyboardInterrupt:
        return None


def _marker(current: bool, checked: bool | None) -> FormattedText:
    result = FormattedText([("class:accent", f"{POINTER} " if current else "  ")])
    if checked is not None:
        result.append(
            ("class:checked", CHECKED + " ")
            if checked
            else ("class:muted", UNCHECKED + " ")
        )
    return result


# Before it is laid out, so that its column fits what is shown.
def _one_line(label: str) -> str:
    return escape_text(label).replace("\n", " ").expandtabs()


def _fit(label: str, width: int) -> str:
    label = _one_line(label)
    length = cell_len(label)
    if length <= width:
        return label
    if width <= 3:
        return "." * max(0, width)
    # Keep the distinguishing end of paths with a common prefix.
    tail = width // 2 - 1
    _, suffix = split_text(label, length - tail)
    return set_cell_size(label, width - tail - 3) + "..." + suffix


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
        size = get_app().output.get_size()
        footer = shortcuts(HELP_MULTI if multiple else HELP_SINGLE, size.columns)
        visible = max(1, min(max_visible, size.rows - 2 - footer.count(("", "\n"))))
        offset = clamp_scroll_offset(index=index, offset=offset, visible=visible)
        selection = f" {len(checked)} selected" if multiple else ""
        position = f"  {index + 1}/{len(options)}" if len(options) > visible else ""
        fragments = question(
            _fit(message, size.columns - len(selection + position) - 3)
        )
        fragments.extend([("class:checked", selection), ("class:muted", position)])
        fragments.append(("", "\n"))
        for position in range(offset, min(offset + visible, len(options))):
            current = position == index
            fragments.extend(
                _marker(current, position in checked if multiple else None)
            )
            fragments.append(
                (
                    "class:selected" if current else "",
                    _fit(options[position][1], size.columns - (6 if multiple else 2)),
                )
            )
            fragments.append(("", "\n"))
        fragments.extend(footer)
        return fragments

    return _run_menu(get_text=get_text, key_bindings=bindings)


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
        fragments = question(message, danger=danger)
        yes_style = "class:destructive" if danger else "class:selected"
        fragments.extend(
            [
                ("", "\n  "),
                (
                    yes_style if value else "",
                    "[ Yes ]" if value else "  Yes  ",
                ),
                ("", "  "),
                ("" if value else "class:selected", "  No  " if value else "[ No ]"),
                ("", "\n"),
            ]
        )
        fragments.extend(shortcuts(HELP_CONFIRM, get_app().output.get_size().columns))
        return fragments

    return _run_menu(get_text=get_text, key_bindings=bindings, wrap_lines=True)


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
                question(message),
                default=default,
                style=menu_style(),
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
            value = session.prompt(question(message), style=menu_style())
            if not confirm_password or value == session.prompt(
                question("Confirm password"), style=menu_style()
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
    detail: str = ""
    status: str = ""


@dataclass
class BrowserState:
    cursor_id: str | None = None
    selected_ids: set[str] = field(default_factory=set)
    search: str = ""
    category: str | None = None
    offset: int = 0

    def filtered_items(self, items: list[BrowserItem]) -> list[BrowserItem]:
        query = self.search.casefold()
        return [
            item
            for item in items
            if (self.category is None or item.category == self.category)
            and (
                not query
                or query in f"{item.label}  {item.detail}  {item.status}".casefold()
            )
        ]

    def reconcile(self, items: list[BrowserItem]) -> list[BrowserItem]:
        self.selected_ids.intersection_update(item.id for item in items)
        filtered = self.filtered_items(items=items)
        if self.cursor_id not in {item.id for item in filtered}:
            self.cursor_id = filtered[0].id if filtered else None
            self.offset = 0
        return filtered


def _browser_view(
    message: str,
    items: list[BrowserItem],
    state: BrowserState,
    width: int,
    height: int,
    max_visible: int,
) -> FormattedText:
    filtered = state.reconcile(items)
    index = next(
        (i for i, item in enumerate(filtered) if item.id == state.cursor_id), 0
    )
    footer = shortcuts(HELP_BROWSER, width)
    visible = max(1, min(max_visible, height - 3 - footer.count(("", "\n"))))
    state.offset = clamp_scroll_offset(index, state.offset, visible)
    page = filtered[state.offset : state.offset + visible]
    position = index + 1 if filtered else 0
    count = f"  {position}/{len(filtered)}"
    selected = f"  {len(state.selected_ids)} selected" if state.selected_ids else ""
    title = _fit(message, width - len(count + selected) - 2)
    category = _fit(state.category or "all", max(5, width // 3))
    filter_label, search_label = (
        ("  Filter  ", "    Search  ") if width >= 48 else ("  Tab ", "  / ")
    )
    search = _fit(
        state.search or "-",
        width - len(filter_label + search_label) - cell_len(category),
    )
    result = FormattedText(
        [
            ("class:accent", f"  {title}"),
            ("class:muted", count),
            ("class:checked", selected),
            ("class:muted", "\n" + filter_label),
            ("", category),
            ("class:muted", search_label),
            ("", search),
            ("", "\n"),
        ]
    )

    # Reserve the status column first. Drop secondary metadata before the name.
    status_width = max((len(item.status) for item in filtered), default=0)
    detail_width = max(
        (cell_len(_one_line(item.detail)) for item in filtered), default=0
    )
    available = min(width, 100) - 6
    if status_width:
        available -= status_width + 2
    if available < detail_width + 18:
        detail_width = 0
    name_width = min(
        max((cell_len(_one_line(item.label)) for item in filtered), default=0),
        available - (detail_width + 2 if detail_width else 0),
    )
    for item in page:
        current = item.id == state.cursor_id
        result.extend(_marker(current, item.id in state.selected_ids))
        name = _fit(item.label, name_width)
        result.append(("class:selected" if current else "", name))
        if detail_width or status_width:
            result.append(("", " " * (name_width - cell_len(name) + 2)))
        if detail_width:
            result.append(
                ("class:muted", set_cell_size(_one_line(item.detail), detail_width))
            )
        if status_width:
            if detail_width:
                result.append(("", "  "))
            result.append((f"class:{item.status}", item.status))
        result.append(("", "\n"))
    if not filtered:
        result.append(("class:muted", "  No matching items.\n"))
    result.extend(footer)
    return result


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
        size = get_app().output.get_size()
        return _browser_view(
            message, items, state, size.columns, size.rows, max_visible
        )

    state.reconcile(items=items)
    while True:
        result = _run_menu(
            get_text=get_text,
            key_bindings=bindings,
        )
        if result is None:
            return ("cancel", None)
        if result[0] != "search":
            return result
        query = prompt_text(message="Search", default=state.search)
        if query is not None:
            state.search = query
            state.reconcile(items=items)
