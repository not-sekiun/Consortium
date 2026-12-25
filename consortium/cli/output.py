import json
import os
import sys
from collections.abc import Iterable, Sequence
from typing import Any, TextIO

from rich import box
from rich.console import Console, ConsoleOptions, RenderableType
from rich.segment import Segment
from rich.table import Table
from rich.text import Text

from consortium.api.models.terminal_text import escape_message, escape_text

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 130


# Escapes text as it is rendered, so that no table or message is forgotten. Rich keeps its
# own control sequences apart from text.
class CLIConsole(Console):
    def render(
        self, renderable: RenderableType, options: ConsoleOptions | None = None
    ) -> Iterable[Segment]:
        for segment in super().render(renderable, options):
            if segment.control:
                yield segment
            else:
                yield Segment(escape_text(segment.text), segment.style)


def _console(*, stderr: bool = False) -> Console:
    # Rich normally retains bold and dim ANSI sequences with NO_COLOR. An empty value
    # does not count: see https://no-color.org.
    return CLIConsole(
        stderr=stderr,
        emoji=False,
        color_system=None if os.environ.get("NO_COLOR") else "auto",
    )


stdout_console = _console()
stderr_console = _console(stderr=True)

STATUS_COLORS = {
    "enabled": "green",
    "tracked": "green",
    "disabled": "yellow",
    "untracked": "yellow",
    "invalid": "red",
    "missing": "red",
}


def extension_status(enabled: bool | None, valid: bool) -> str:
    return "invalid" if not valid else "enabled" if enabled else "disabled"


def status_text(status: str) -> Text:
    return Text(status, style=STATUS_COLORS.get(status, ""))


# One message on a line of its own, for output that is not laid out.
def print_line(text: str) -> None:
    print(escape_message(text))  # noqa: T201 - escaped here for every caller


def supports_layout() -> bool:
    return stdout_console.is_terminal and not stdout_console.is_dumb_terminal


# As `escape_message`, but keeps the styles. Before the listing is laid out, so that its
# columns fit what is shown.
def _escape_cell(cell: Text) -> Text:
    cell.plain = escape_text(cell.plain)
    return Text("\n    ").join(cell.split("\n"))


def print_listing(
    title: str,
    headers: tuple[str, ...],
    rows: Sequence[tuple[Text, ...]],
    *,
    min_width: int,
    numeric: tuple[str, ...] = (),
    id_column: str | None = None,
) -> None:
    heading = Text().append(title, style="bold cyan")
    heading.append(f"  /  {len(rows)}", style="dim")
    stdout_console.print(heading)
    if not rows:
        stdout_console.print(Text("No matching entries.", style="dim"))
        return

    rows = [tuple(_escape_cell(cell) for cell in row) for row in rows]
    # Keep long identifiers and paths copyable when columns would get squeezed.
    if stdout_console.width < min_width or not supports_layout():
        for row in rows:
            entry = Text()
            entry.append(row[0])
            entry.stylize("bold")
            for label, value in zip(headers[1:], row[1:], strict=True):
                entry.append(f"\n  {label}  ", style="dim")
                entry.append(value)
            stdout_console.print(entry)
        return

    table = Table(
        box=box.SIMPLE_HEAD
        if stdout_console.encoding.lower().startswith("utf")
        else None,
        show_edge=False,
        pad_edge=False,
        border_style="dim",
        header_style="bold",
        highlight=False,
    )
    for index, header in enumerate(headers):
        table.add_column(
            header,
            style="bold" if index == 0 else "",
            justify="right" if header in numeric else "left",
            # Keep UUIDs on one line, but fold long paths and descriptions.
            no_wrap=header in numeric,
            width=36 if header == id_column else None,
            overflow="fold",
        )
    for row in rows:
        table.add_row(*row)
    stdout_console.print(table)


def print_fields(fields: dict[str, str], *, title: str | None = None) -> None:
    if not supports_layout():
        if title:
            print_line(title)
        for label, value in fields.items():
            print_line(f"{label}: {value}")
        return

    if title:
        stdout_console.print(Text(escape_message(title), style="bold cyan"))
    grid = Table.grid(padding=(0, 2), pad_edge=False)
    grid.add_column(style="dim", overflow="fold")
    grid.add_column(overflow="fold")
    for label, value in fields.items():
        if label in {"Status", "Manifest state"}:
            text = status_text(value)
        else:
            text = Text(
                escape_text(value), style="red" if label == "Validation error" else ""
            )
        grid.add_row(Text(label), text)
    stdout_console.print(grid)


def build_json_envelope(
    ok: bool,
    result: Any = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {"ok": ok, "result": result, "errors": errors if errors is not None else []}


def emit_json(
    ok: bool,
    result: Any = None,
    errors: list[dict[str, Any]] | None = None,
    stream: TextIO | None = None,
) -> None:
    envelope = build_json_envelope(ok=ok, result=result, errors=errors)
    print(json.dumps(envelope), file=sys.stdout if stream is None else stream)


def print_error(message: str) -> None:
    stderr_console.print(
        Text.assemble(("Error: ", "bold red"), escape_message(message))
    )


def print_warning(message: str) -> None:
    stderr_console.print(
        Text.assemble(("Warning: ", "bold yellow"), escape_message(message))
    )


def print_note(message: str) -> None:
    stderr_console.print(
        Text.assemble(("Note: ", "bold cyan"), escape_message(message))
    )


def print_success(message: str) -> None:
    stdout_console.print(Text(escape_message(message), style="green"))


class CLIError(Exception):
    exit_code = EXIT_ERROR


class CLIUsageError(CLIError):
    exit_code = EXIT_USAGE


class CLIOperationError(CLIError):
    exit_code = EXIT_ERROR
