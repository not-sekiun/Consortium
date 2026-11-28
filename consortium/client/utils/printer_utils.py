from rich.columns import Columns
from rich.console import Console
from rich.panel import Panel
from rich.pretty import Pretty
from rich.text import Text

# Global Rich console instance for the client to use for printing.
console = Console(emoji=False)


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
