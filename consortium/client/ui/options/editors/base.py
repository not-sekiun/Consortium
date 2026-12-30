from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any, NamedTuple

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.keys import Keys
from prompt_toolkit.layout import AnyContainer, Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.utils import get_cwidth
from rich.text import Text

from consortium.client.ui.console import console
from consortium.terminal.text import escape_text

# The widest a picker draws, however wide the terminal is.
_MAX_WIDTH = 72
# The most rows a picker shows at once. The rest scroll.
_MAX_ROWS = 8
_INDENT = "  "
# Below this width a picker leaves out the indent, the description and the rules.
_COMPACT_WIDTH = 44
_FOCUS_STYLE = "bold ansicyan"
_DIM_STYLE = "ansibrightblack"

type Fragments = list[tuple[str, str]]
# A key and what it does, as shown in the hints under a picker.
type Hint = tuple[str, str]


class Cancelled(Enum):
    CANCELLED = "cancelled"


# What an editor returns when the user leaves without applying anything. No value can be
# confused with it, not even `None`, which is a value of an unset option.
CANCELLED = Cancelled.CANCELLED


class Cell(NamedTuple):
    text: str
    style: str = ""


@dataclass(frozen=True, slots=True)
class PickerItem:
    value: Any
    label: str
    cells: tuple[Cell, ...] = ()


# Text from a template or an agent, made safe and fit for one line.
def single_line(text: str) -> str:
    return escape_text(text).replace("\n", " ").replace("\t", " ")


def fit(text: str, width: int) -> str:
    if width <= 0:
        return ""
    if get_cwidth(text) <= width:
        return text
    ellipsis = console.symbols.ellipsis
    shown = ""
    for character in text:
        if get_cwidth(shown + character + ellipsis) > width:
            break
        shown += character
    return shown + ellipsis


def wrap(text: str, width: int) -> list[str]:
    lines = Text(single_line(text)).wrap(console, width)
    return [line.plain.rstrip() for line in lines]


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - get_cwidth(text))


# The part of the terminal that an editor draws in.
class Frame(NamedTuple):
    indent: str
    inner: int  # The width that is left after the indent
    compact: bool


def current_frame() -> Frame:
    width = max(12, min(get_app().output.get_size().columns - 1, _MAX_WIDTH))
    compact = width < _COMPACT_WIDTH
    indent = "" if compact else _INDENT
    return Frame(indent=indent, inner=width - len(indent), compact=compact)


def render_rule(frame: Frame) -> Fragments:
    return [(_DIM_STYLE, frame.indent + console.symbols.line * frame.inner)]


# The title, with the status to its right, and the description.
def render_heading(
    frame: Frame, title: str, status: str, description: str
) -> list[Fragments]:
    title = fit(single_line(title), frame.inner)
    status = fit(single_line(status), max(0, frame.inner - get_cwidth(title) - 2))
    gap = " " * max(2, frame.inner - get_cwidth(title) - get_cwidth(status))
    lines: list[Fragments] = [
        [(_FOCUS_STYLE, frame.indent + title), ("", gap), (_DIM_STYLE, status)]
    ]
    if frame.compact:
        return lines
    if description:
        lines.extend(
            [(_DIM_STYLE, frame.indent + line)]
            for line in wrap(description, frame.inner)
        )
    lines.append([])
    return lines


def render_hints(frame: Frame, lines: list[list[Hint]]) -> list[Fragments]:
    if any(
        sum(len(key) + len(action) + 4 for key, action in line) > frame.inner
        for line in lines
    ):
        flat = [hint for line in lines for hint in line]
        lines, current, used = [], [], 0
        for key, action in flat:
            size = len(key) + len(action) + 4
            if current and used + size > frame.inner:
                lines.append(current)
                current, used = [], 0
            current.append((key, action))
            used += size
        lines.append(current)
    rendered: list[Fragments] = []
    for line in lines:
        fragments: Fragments = [("", frame.indent)]
        for key, action in line:
            fragments.extend([("bold", key), (_DIM_STYLE, f" {action}   ")])
        rendered.append(fragments)
    return rendered


def join_lines(lines: list[Fragments]) -> FormattedText:
    return FormattedText(
        [fragment for line in lines for fragment in [*line, ("", "\n")]][:-1]
    )


def add_cancel_bindings(bindings: KeyBindings) -> None:
    @bindings.add("escape", eager=True)
    @bindings.add("c-c", eager=True)
    def cancel(event: KeyPressEvent) -> None:
        event.app.exit(result=CANCELLED)


# Draws inline and erases itself when it is done, so that only what the caller prints
# stays in the scrollback.
async def run_inline(container: AnyContainer, bindings: KeyBindings) -> Any:
    application: Application[Any] = Application(
        layout=Layout(container),
        key_bindings=bindings,
        color_depth=ColorDepth.DEPTH_1_BIT if console.no_color else None,
        erase_when_done=True,
        full_screen=False,
    )
    # A lone Escape key is told apart from the start of an arrow key by waiting.
    application.ttimeoutlen = 0.05
    with patch_stdout(raw=True):
        return await application.run_async(handle_sigint=False)


# Asks for a new value of an option.
class Editor[TResult](ABC):
    @abstractmethod
    async def run(self) -> TResult | Cancelled:
        """Return the new value, or `CANCELLED` to keep the old one."""


# A search box over a list of rows that scroll inside a small area of the terminal. The
# subclasses decide what a row looks like, what the keys do and what Enter returns.
class Picker[TResult](Editor[TResult]):
    def __init__(
        self,
        title: str,
        description: str,
        items: list[PickerItem],
        focus: int,
        query: str = "",
    ):
        self.title = title
        self.description = description
        self.items = items
        self.query = query
        self.focus = focus
        self._top = 0
        self._capacity = _MAX_ROWS

    @abstractmethod
    def status(self) -> str:
        """Shown to the right of the title."""

    @abstractmethod
    def row_prefix(self, item: PickerItem) -> str:
        """Leads every row and has the same width on all of them."""

    @abstractmethod
    def hints(self) -> list[list[Hint]]:
        """The keys under the list, one list of them for each line."""

    @abstractmethod
    def accept(self, item: PickerItem | None) -> TResult:
        """What Enter returns, given the row under the focus if there is one."""

    # Whether Enter does anything, given the row under the focus if there is one.
    def can_accept(self, item: PickerItem | None) -> bool:
        return item is not None

    def row_style(self, item: PickerItem) -> str:
        return ""

    # What stands between the list and the keys, each fragment on lines of its own.
    # An empty one is a blank line.
    def detail_lines(self, item: PickerItem | None) -> Fragments:
        return []

    def empty_message(self) -> str:
        return "No matches. Backspace to widen."

    def add_bindings(self, bindings: KeyBindings) -> None:
        return None

    def visible(self) -> list[int]:
        query = self.query.casefold()
        return [
            index
            for index, item in enumerate(self.items)
            if query in item.label.casefold()
        ]

    def focused_item(self) -> PickerItem | None:
        if self.focus in self.visible():
            return self.items[self.focus]
        return None

    def _keep_focus_visible(self) -> None:
        visible = self.visible()
        if visible and self.focus not in visible:
            self.focus = visible[0]

    def _move(self, step: int, wrap: bool = True) -> None:
        visible = self.visible()
        if not visible:
            return
        position = visible.index(self.focus)
        if wrap:
            position = (position + step) % len(visible)
        else:
            position = max(0, min(len(visible) - 1, position + step))
        self.focus = visible[position]

    def _create_bindings(self) -> KeyBindings:
        bindings = KeyBindings()

        @bindings.add("up")
        def move_up(event: KeyPressEvent) -> None:
            self._move(-1)

        @bindings.add("down")
        def move_down(event: KeyPressEvent) -> None:
            self._move(1)

        @bindings.add("pageup")
        def page_up(event: KeyPressEvent) -> None:
            self._move(-self._capacity, wrap=False)

        @bindings.add("pagedown")
        def page_down(event: KeyPressEvent) -> None:
            self._move(self._capacity, wrap=False)

        @bindings.add("home")
        def first(event: KeyPressEvent) -> None:
            self._move(-len(self.items), wrap=False)

        @bindings.add("end")
        def last(event: KeyPressEvent) -> None:
            self._move(len(self.items), wrap=False)

        add_cancel_bindings(bindings)

        @bindings.add("enter", eager=True)
        @bindings.add("c-j", eager=True)
        def apply(event: KeyPressEvent) -> None:
            item = self.focused_item()
            if self.can_accept(item):
                event.app.exit(result=self.accept(item))

        @bindings.add("backspace")
        def erase(event: KeyPressEvent) -> None:
            self.query = self.query[:-1]
            self._keep_focus_visible()

        @bindings.add("c-u")
        def clear(event: KeyPressEvent) -> None:
            self.query = ""

        # Without its line breaks, which a copied name often ends with.
        @bindings.add(Keys.BracketedPaste)
        def paste(event: KeyPressEvent) -> None:
            self.query += "".join(filter(str.isprintable, event.data))
            self._keep_focus_visible()

        @bindings.add("<any>")
        def type_character(event: KeyPressEvent) -> None:
            if event.data.isprintable():
                self.query += event.data
                self._keep_focus_visible()

        self.add_bindings(bindings)
        return bindings

    def _render(self) -> FormattedText:
        frame = current_frame()
        indent, inner, compact = frame
        heading = render_heading(
            frame=frame,
            title=self.title,
            status=self.status(),
            description=self.description,
        )
        search: Fragments = [
            (_DIM_STYLE, indent + "Search  "),
            ("", fit(single_line(self.query), max(1, inner - 9))),
            (_FOCUS_STYLE, console.symbols.cursor),
        ]
        rule = [] if compact else [render_rule(frame)]
        divider: list[Fragments] = rule or [[]]
        details: list[Fragments] = []
        for style, text in self.detail_lines(self.focused_item()):
            if text:
                details.extend([(style, indent + line)] for line in wrap(text, inner))
            else:
                details.append([])
        if details:
            details.append([])
        hints = render_hints(frame=frame, lines=self.hints())

        # What the keys act on has to be visible, so a terminal without the room for
        # everything goes without the details first, and then without the description.
        layouts: list[tuple[list[Fragments], list[Fragments]]] = [
            ([*heading, search, *rule], [*divider, *details, *hints]),
            ([*heading, search, *rule], [*divider, *hints]),
            ([heading[0], search], [[], *hints]),
            ([search], []),
        ]
        rows = get_app().output.get_size().rows
        for head, foot in layouts:
            # Two more lines may tell how many rows are above and below.
            room = rows - 1 - len(head) - len(foot) - 2
            if room >= 1:
                break
        self._capacity = max(1, min(_MAX_ROWS, room))
        return join_lines([*head, *self._render_rows(indent, inner), *foot])

    def _render_rows(self, indent: str, inner: int) -> list[Fragments]:
        symbols = console.symbols
        visible = self.visible()
        if not visible:
            return [
                [("ansiyellow", indent + fit(self.empty_message(), inner))],
            ]
        position = visible.index(self.focus)
        if position < self._top:
            self._top = position
        elif position >= self._top + self._capacity:
            self._top = position - self._capacity + 1
        self._top = max(0, min(self._top, len(visible) - self._capacity))
        shown = visible[self._top : self._top + self._capacity]

        label_width = max(get_cwidth(single_line(item.label)) for item in self.items)
        cell_widths = [
            max(get_cwidth(single_line(item.cells[column].text)) for item in self.items)
            for column in range(max(len(item.cells) for item in self.items))
        ]
        lines: list[Fragments] = []
        above = self._top
        if above:
            lines.append(
                [(_DIM_STYLE, f"{indent}  {symbols.up} {above} more")],
            )
        for index in shown:
            item = self.items[index]
            focused = index == self.focus
            pointer = symbols.pointer if focused else " "
            text = f"{indent}{pointer} {self.row_prefix(item)}" + pad(
                single_line(item.label), label_width
            )
            style = _FOCUS_STYLE if focused else self.row_style(item)
            line: Fragments = [(style, text)]
            for column, cell in enumerate(item.cells):
                line.append(
                    (
                        _FOCUS_STYLE if focused else cell.style,
                        "  " + pad(single_line(cell.text), cell_widths[column]),
                    )
                )
            # Cut the whole row, to keep a long label from wrapping onto a second line.
            lines.append(_fit_fragments(line, inner + len(indent)))
        below = len(visible) - self._top - len(shown)
        if below:
            lines.append([(_DIM_STYLE, f"{indent}  {symbols.down} {below} more")])
        return lines

    async def run(self) -> TResult | Cancelled:
        return await run_inline(
            container=Window(
                FormattedTextControl(self._render, focusable=True, show_cursor=False),
                dont_extend_height=True,
            ),
            bindings=self._create_bindings(),
        )


def _fit_fragments(fragments: Fragments, width: int) -> Fragments:
    fitted: Fragments = []
    remaining = width
    for style, text in fragments:
        if remaining <= 0:
            break
        piece = text if get_cwidth(text) <= remaining else fit(text, remaining)
        fitted.append((style, piece))
        remaining -= get_cwidth(piece)
    return fitted
