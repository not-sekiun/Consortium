import json
import sys
from typing import Any, TextIO

from rich.console import Console
from rich.text import Text

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_CANCELLED = 130

stdout_console = Console(emoji=False)
stderr_console = Console(stderr=True, emoji=False)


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
    stderr_console.print(Text(f"Error: {message}", style="red"))


def print_warning(message: str) -> None:
    stderr_console.print(Text(f"Warning: {message}", style="yellow"))


def print_note(message: str) -> None:
    stderr_console.print(Text(f"Note: {message}", style="dim"))


def print_success(message: str) -> None:
    stdout_console.print(Text(message, style="green"))


class CLIError(Exception):
    exit_code = EXIT_ERROR


class CLIUsageError(CLIError):
    exit_code = EXIT_USAGE


class CLIOperationError(CLIError):
    exit_code = EXIT_ERROR
