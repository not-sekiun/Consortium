import re
from collections.abc import Iterable

from rich.columns import Columns
from rich.console import Console, ConsoleOptions, RenderableType
from rich.panel import Panel
from rich.pretty import Pretty
from rich.segment import Segment
from rich.text import Text

# Every control character except tab and newline.
_CONTROL_CHARACTERS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


# Names, errors and output can come from an agent, which can be hostile. A terminal acts on
# control characters, for example by clearing the screen or changing the clipboard.
def escape_control_characters(text: str) -> str:
    return _CONTROL_CHARACTERS.sub(lambda match: ascii(match[0])[1:-1], text)


# Escapes text as it is rendered, so that no table, panel or message is forgotten. Rich
# keeps its own control sequences apart from text.
class ClientConsole(Console):
    def render(
        self, renderable: RenderableType, options: ConsoleOptions | None = None
    ) -> Iterable[Segment]:
        for segment in super().render(renderable, options):
            if segment.control:
                yield segment
            else:
                yield Segment(escape_control_characters(segment.text), segment.style)


# Global Rich console instance for the client to use for printing.
console = ClientConsole(emoji=False)


def print_success(*args, markup: bool = False, emoji: bool = False, **kwargs):
    status_prefix = Text("[+]", style="bold green", end="")
    console.print(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)


def print_error(
    *args,
    exc: Exception | None = None,
    exc_cause_depth: int = 2,
    markup: bool = False,
    emoji: bool = False,
    **kwargs,
):
    status_prefix = Text("[-]", style="bold red", end="")
    console.print(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)

    if exc is not None:
        depth = 0

        while exc is not None and depth < exc_cause_depth:
            line = Text(f"    {'   ' * depth}")
            line.append("╰─", style="red")
            line.append(" ")
            line.append(type(exc).__name__, style="red")
            if str(exc):
                line.append(f": {exc}")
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
                Text("╰─", style="bold cyan"),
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
    console.print(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)


def print_warning(*args, markup: bool = False, emoji: bool = False, **kwargs):
    status_prefix = Text("[!]", style="bold yellow", end="")
    console.print(status_prefix, *args, markup=markup, emoji=emoji, **kwargs)
