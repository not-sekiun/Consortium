from collections.abc import Iterable
from dataclasses import dataclass

from rich.console import Console, ConsoleOptions, RenderableType
from rich.segment import Segment

from consortium.terminal.support import SymbolsSetting, use_unicode
from consortium.terminal.text import escape_text

# The symbols that Rich draws whatever the encoding: the end of text it cuts off, and in a
# traceback the line that raised and the position of a syntax error.
_RICH_SYMBOLS_AS_ASCII = str.maketrans({"…": "~", "❱": ">", "▲": "^"})


# What the client itself draws with.
@dataclass(frozen=True, slots=True)
class Symbols:
    prompt: str
    bullet: str
    branch: str  # Leads from an error to its cause or its details
    line: str
    heavy_line: str
    spinner: str  # The name of one of Rich's spinners
    pointer: str  # Marks the focused row of a picker
    checked: str
    unchecked: str
    selected: str  # A chosen radio button
    unselected: str
    arrow: str  # From the old value to the new one
    cursor: str  # The text cursor of a search box drawn by a picker
    up: str
    down: str
    navigate: str  # The keys that move the focus
    sideways: str  # The keys that move it between things on one line
    ellipsis: str
    separator: str  # Between two facts on one line


_UNICODE_SYMBOLS = Symbols(
    prompt="❯",
    bullet="•",
    branch="╰─",
    line="─",
    heavy_line="━",
    spinner="dots",
    pointer="›",
    checked="[✓]",
    unchecked="[ ]",
    selected="●",
    unselected="○",
    arrow="→",
    cursor="▏",
    up="↑",
    down="↓",
    navigate="↑↓",
    sideways="←→",
    ellipsis="…",
    separator="·",
)
_ASCII_SYMBOLS = Symbols(
    prompt=">",
    bullet="*",
    branch="`-",
    line="-",
    heavy_line="=",
    spinner="line",
    pointer=">",
    checked="[x]",
    unchecked="[ ]",
    selected="(*)",
    unselected="( )",
    arrow="->",
    cursor="_",
    up="^",
    down="v",
    navigate="Up/Down",
    sideways="Left/Right",
    ellipsis="~",
    separator="-",
)


# Escapes text as it is rendered, so that no table, panel or message is forgotten. Rich
# keeps its own control sequences apart from text.
class ClientConsole(Console):
    _symbols_setting: SymbolsSetting = "auto"

    # Set up anew rather than replaced, as every module holds this one console.
    def configure(self, color: bool, symbols: SymbolsSetting) -> None:
        if color and self.color_system is None:
            # Not a terminal, for which Rich finds no colors. On Windows it would also
            # leave them out as if for the legacy console.
            super().__init__(emoji=False, color_system="256", legacy_windows=False)
        else:
            super().__init__(emoji=False)
        self.no_color = not color
        self._symbols_setting = symbols

    # Whether to draw with more than ASCII.
    @property
    def unicode(self) -> bool:
        return use_unicode(setting=self._symbols_setting)

    @property
    def symbols(self) -> Symbols:
        return _UNICODE_SYMBOLS if self.unicode else _ASCII_SYMBOLS

    # Rich draws tables, panels and progress bars with ASCII for an encoding that is not
    # UTF-8. It does not look at whether the terminal can show more.
    @property
    def encoding(self) -> str:
        return super().encoding if self.unicode else "ascii"

    def render(
        self, renderable: RenderableType, options: ConsoleOptions | None = None
    ) -> Iterable[Segment]:
        unicode = self.unicode
        for segment in super().render(renderable, options):
            if segment.control:
                yield segment
                continue
            text = escape_text(segment.text)
            yield Segment(
                text if unicode else text.translate(_RICH_SYMBOLS_AS_ASCII),
                segment.style,
            )


# Global Rich console instance for the client to use for printing.
console = ClientConsole(emoji=False)
