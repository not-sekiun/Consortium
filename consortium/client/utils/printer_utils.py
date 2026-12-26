from collections.abc import Iterable

from rich.columns import Columns
from rich.console import (
    Console,
    ConsoleOptions,
    ConsoleRenderable,
    RenderableType,
    RichCast,
)
from rich.panel import Panel
from rich.pretty import Pretty
from rich.segment import Segment
from rich.text import Text

from consortium.terminal.support import SymbolsSetting, use_unicode
from consortium.terminal.text import escape_message, escape_text

# The symbols that Rich draws whatever the encoding: the end of text it cuts off, and in a
# traceback the line that raised and the position of a syntax error.
_ASCII_SYMBOLS = str.maketrans({"…": "~", "❱": ">", "▲": "^"})


# Escapes text as it is rendered, so that no table, panel or message is forgotten. Rich
# keeps its own control sequences apart from text.
class ClientConsole(Console):
    symbols: SymbolsSetting = "auto"

    # Set up anew rather than replaced, as every module holds this one console.
    def configure(self, color: bool, symbols: SymbolsSetting) -> None:
        if color and self.color_system is None:
            # Not a terminal, for which Rich finds no colors. On Windows it would also
            # leave them out as if for the legacy console.
            super().__init__(emoji=False, color_system="256", legacy_windows=False)
        else:
            super().__init__(emoji=False)
        self.no_color = not color
        self.symbols = symbols

    # Whether to draw with more than ASCII.
    @property
    def unicode(self) -> bool:
        return use_unicode(setting=self.symbols)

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
                text if unicode else text.translate(_ASCII_SYMBOLS), segment.style
            )


# Global Rich console instance for the client to use for printing.
console = ClientConsole(emoji=False)


def _print_message(prefix: Text, *args, **kwargs):
    parts = (
        arg
        if isinstance(arg, (ConsoleRenderable, RichCast))
        else escape_message(str(arg))
        for arg in args
    )
    console.print(prefix, *parts, **kwargs)


def print_success(*args, markup: bool = False, emoji: bool = False, **kwargs):
    status_prefix = Text("[+]", style="bold green", end="")
    _print_message(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)


def print_error(
    *args,
    exc: Exception | None = None,
    exc_cause_depth: int = 2,
    markup: bool = False,
    emoji: bool = False,
    **kwargs,
):
    status_prefix = Text("[-]", style="bold red", end="")
    _print_message(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)

    if exc is not None:
        depth = 0

        while exc is not None and depth < exc_cause_depth:
            line = Text(f"    {'   ' * depth}")
            line.append("╰─" if console.unicode else "`-", style="red")
            line.append(" ")
            line.append(type(exc).__name__, style="red")
            if str(exc):
                line.append(f": {escape_message(str(exc))}")
            console.print(line)
            exc = exc.__cause__
            depth += 1

        remaining_exc_count = 0
        while exc is not None:
            remaining_exc_count += 1
            exc = exc.__cause__
        if remaining_exc_count > 0:
            console.print(
                f"    {'   ' * depth}... and {remaining_exc_count} more exception(s)",
                markup=False,
                emoji=False,
            )


def print_error_detail(detail: object) -> None:
    console.print(
        Columns(
            [
                Text("╰─" if console.unicode else "`-", style="bold cyan"),
                Panel(
                    Pretty(detail),
                    title="Error Detail",
                    style="bold cyan",
                    expand=False,
                    title_align="left",
                ),
            ],
            expand=False,
            padding=(0, 0),
        )
    )


def print_info(*args, markup: bool = False, emoji: bool = False, **kwargs):
    status_prefix = Text("[*]", style="bold blue", end="")
    _print_message(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)


def print_warning(*args, markup: bool = False, emoji: bool = False, **kwargs):
    status_prefix = Text("[!]", style="bold yellow", end="")
    _print_message(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)
