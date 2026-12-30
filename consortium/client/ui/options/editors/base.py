from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum
from typing import Any, NamedTuple

from prompt_toolkit.application import Application, get_app
from prompt_toolkit.formatted_text import FormattedText
from prompt_toolkit.key_binding import KeyBindings, KeyPressEvent
from prompt_toolkit.layout import Layout, Window
from prompt_toolkit.layout.controls import FormattedTextControl
from prompt_toolkit.output import ColorDepth
from prompt_toolkit.patch_stdout import patch_stdout
from prompt_toolkit.utils import get_cwidth

from consortium.client.ui.console import console
from consortium.terminal.text import escape_text

# The widest a picker draws, however wide the terminal is.
_MAX_WIDTH = 72
# The most rows a picker shows at once. The rest scroll.
_MAX_ROWS = 8
_INDENT = "  "
# Below this width a picker leaves out the indent, the blank line and the rules.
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


def pad(text: str, width: int) -> str:
    return text + " " * max(0, width - get_cwidth(text))


# A search box over a list of rows that scroll inside a small area of the terminal. The
# subclasses decide what a row looks like, what the keys do and what Enter returns. It
# draws inline and erases itself when it is done, so that only what the caller prints
# stays in the scrollback.
class Picker[TResult](ABC):
    # Whether Enter needs a row under the focus. A picker of checkboxes applies without.
    needs_focused_item = True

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

    def row_style(self, item: PickerItem) -> str:
        return ""

    def detail_lines(self, item: PickerItem) -> Fragments:
        return []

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

        @bindings.add("escape", eager=True)
        @bindings.add("c-c", eager=True)
        def cancel(event: KeyPressEvent) -> None:
            event.app.exit(result=CANCELLED)

        @bindings.add("enter", eager=True)
        @bindings.add("c-j", eager=True)
        def apply(event: KeyPressEvent) -> None:
            item = self.focused_item()
            if item is None and self.needs_focused_item:
                return
            event.app.exit(result=self.accept(item))

        @bindings.add("backspace")
        def erase(event: KeyPressEvent) -> None:
            self.query = self.query[:-1]
            self._keep_focus_visible()

        @bindings.add("c-u")
        def clear(event: KeyPressEvent) -> None:
            self.query = ""

        @bindings.add("<any>")
        def type_character(event: KeyPressEvent) -> None:
            if event.data.isprintable():
                self.query += event.data
                self._keep_focus_visible()

        self.add_bindings(bindings)
        return bindings

    def _render(self) -> FormattedText:
        size = get_app().output.get_size()
        width = max(12, min(size.columns - 1, _MAX_WIDTH))
        compact = width < _COMPACT_WIDTH
        indent = "" if compact else _INDENT
        inner = width - len(indent)
        symbols = console.symbols
        rule: Fragments = [(_DIM_STYLE, indent + symbols.line * inner)]

        head: list[Fragments] = []
        title = fit(single_line(self.title), inner)
        status = fit(single_line(self.status()), max(0, inner - get_cwidth(title) - 2))
        gap = " " * max(2, inner - get_cwidth(title) - get_cwidth(status))
        head.append(
            [(_FOCUS_STYLE, indent + title), ("", gap), (_DIM_STYLE, status)],
        )
        if self.description and not compact:
            head.append(
                [(_DIM_STYLE, indent + fit(single_line(self.description), inner))]
            )
        if not compact:
            head.append([])
        head.append(
            [
                (_DIM_STYLE, indent + "Search  "),
                ("", fit(single_line(self.query), max(1, inner - 9))),
                (_FOCUS_STYLE, symbols.cursor),
            ]
        )
        if not compact:
            head.append(rule)

        item = self.focused_item()
        foot: list[Fragments] = [] if compact else [rule]
        if item is not None:
            foot.extend(
                [(style, indent + fit(text, inner))]
                for style, text in self.detail_lines(item)
            )
        foot.extend(self._render_hints(indent=indent, inner=inner))

        # Two more lines may tell how many rows are above and below.
        room = size.rows - 1 - len(head) - len(foot) - 2
        self._capacity = max(1, min(_MAX_ROWS, room))
        return FormattedText(
            [
                fragment
                for line in [*head, *self._render_rows(indent, inner), *foot]
                for fragment in [*line, ("", "\n")]
            ][:-1]
        )

    def _render_hints(self, indent: str, inner: int) -> list[Fragments]:
        lines = self.hints()
        if any(
            sum(len(key) + len(action) + 4 for key, action in line) > inner
            for line in lines
        ):
            flat = [hint for line in lines for hint in line]
            lines, current, used = [], [], 0
            for key, action in flat:
                size = len(key) + len(action) + 4
                if current and used + size > inner:
                    lines.append(current)
                    current, used = [], 0
                current.append((key, action))
                used += size
            lines.append(current)
        rendered: list[Fragments] = []
        for line in lines:
            fragments: Fragments = [("", indent)]
            for key, action in line:
                fragments.extend([("bold", key), (_DIM_STYLE, f" {action}   ")])
            rendered.append(fragments)
        return rendered

    def _render_rows(self, indent: str, inner: int) -> list[Fragments]:
        symbols = console.symbols
        visible = self.visible()
        if not visible:
            return [
                [("ansiyellow", indent + fit("No matches. Backspace to widen.", inner))]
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
        application: Application[TResult | Cancelled] = Application(
            layout=Layout(
                Window(
                    FormattedTextControl(
                        self._render, focusable=True, show_cursor=False
                    ),
                    dont_extend_height=True,
                )
            ),
            key_bindings=self._create_bindings(),
            color_depth=ColorDepth.DEPTH_1_BIT if console.no_color else None,
            erase_when_done=True,
            full_screen=False,
        )
        # A lone Escape key is told apart from the start of an arrow key by waiting.
        application.ttimeoutlen = 0.05
        with patch_stdout(raw=True):
            return await application.run_async(handle_sigint=False)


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
