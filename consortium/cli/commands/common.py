import argparse
import dataclasses
import enum
import pathlib
import sys
from typing import Any

from consortium.cli.output import CLIUsageError

# Stored by argparse when a password option is given without a value.
PASSWORD_FROM_INPUT = object()
PASSWORD_HELP = (
    "With no value, reads the password from standard input (a hidden prompt in a "
    "terminal). A value given here is visible in shell history and process listings."
)


class CLIArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise CLIUsageError(message)


def add_json_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--json", action="store_true", help="Print a JSON result envelope"
    )


def add_dry_run_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--dry-run", action="store_true", help="Preview changes without modifying disk"
    )


def add_yes_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--yes", action="store_true", help="Skip interactive confirmation prompts"
    )


def add_interactive_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--interactive", action="store_true", help="Prompt interactively for inputs"
    )


def add_password_option(
    parser: argparse._ActionsContainer, flag: str, help: str
) -> None:
    # A bare flag must not be followed by a positional argument, which argparse would
    # take as the password.
    parser.add_argument(
        flag,
        nargs="?",
        const=PASSWORD_FROM_INPUT,
        default=None,
        metavar="PASSWORD",
        help=f"{help} {PASSWORD_HELP}",
    )


def read_password_option(value: Any, confirm_password: bool) -> str | None:
    # Returns the option's value, or for a bare flag the password from standard input.
    # Cancelling the terminal prompt raises KeyboardInterrupt.
    if value is not PASSWORD_FROM_INPUT:
        return value
    if sys.stdin.isatty():
        from consortium.cli.ui import widgets

        password = widgets.prompt_password(
            message="Password", confirm_password=confirm_password
        )
        if password is None:
            raise KeyboardInterrupt
    else:
        line = sys.stdin.readline()
        password = line[:-2] if line.endswith("\r\n") else line.rstrip("\n")
    if not password:
        raise CLIUsageError("The password read from standard input is empty.")
    return password


def add_verbose_option_to_direct_commands(
    commands: argparse._SubParsersAction,
) -> None:
    # Only direct commands get --verbose: the interactive browsers draw a full-screen
    # prompt_toolkit UI, and log lines written to stderr would corrupt it.
    for name, parser in commands.choices.items():
        if name != "browse":
            parser.add_argument(
                "--verbose",
                action="store_true",
                help="Print diagnostic logs to stderr",
            )


def json_value(value: Any) -> Any:
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {
            field.name: json_value(value=getattr(value, field.name))
            for field in dataclasses.fields(value)
        }
    if isinstance(value, pathlib.Path):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, dict):
        return {str(key): json_value(value=item) for key, item in value.items()}
    if isinstance(value, (set, frozenset)):
        return [json_value(value=item) for item in sorted(value, key=str)]
    if isinstance(value, (list, tuple)):
        return [json_value(value=item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)
