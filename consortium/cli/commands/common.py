import argparse
import dataclasses
import enum
import functools
import pathlib
import sys
from collections.abc import Callable
from typing import Any, get_args

from consortium.cli.output import CLIUsageError
from consortium.terminal.support import ColorSetting, SymbolsSetting

# Stored by argparse when a password option is given without a value.
PASSWORD_FROM_INPUT = sentinel("PASSWORD_FROM_INPUT")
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


def add_config_section(
    parser: argparse.ArgumentParser, section: str
) -> argparse._ArgumentGroup:
    # A group for the options that override one section of a config file. Each option's
    # `dest` is the path of its setting in the file, such as `server.ssl.keyfile`. An
    # option that is not given is left out of the parsed arguments, so the ones with a
    # dotted name are the overrides.
    return parser.add_argument_group(
        title=f"{section} settings",
        description=f"Override `{section}` in the configuration file for this run.",
        argument_default=argparse.SUPPRESS,
    )


# An option type that reads `none` as no value, like `null` in a config file.
def or_none(convert: Callable[[str], Any]) -> Callable[[str], Any]:
    # `wraps` because argparse names the type in its error messages.
    @functools.wraps(convert)
    def convert_or_none(text: str) -> Any:
        return None if text.lower() == "none" else convert(text)

    return convert_or_none


def path_option(text: str) -> str:
    # A path on the command line is relative to the working directory, while one in a
    # config file is relative to the project root.
    return str(pathlib.Path.cwd() / text)


def _count_or_text(text: str) -> int | str:
    return int(text) if text.isdecimal() else text


def add_logging_options(parser: argparse.ArgumentParser) -> argparse._ArgumentGroup:
    logging = add_config_section(parser=parser, section="logging")
    logging.add_argument(
        "--log-level",
        dest="logging.level",
        type=str.upper,
        choices=("TRACE", "DEBUG", "INFO", "SUCCESS", "WARNING", "ERROR", "CRITICAL"),
        help="Lowest severity to log.",
    )
    logging.add_argument(
        "-d",
        "--debug",
        dest="logging.level",
        action="store_const",
        const="DEBUG",
        help="Same as --log-level DEBUG.",
    )
    logging.add_argument(
        "--log-file",
        dest="logging.log_file",
        type=or_none(path_option),
        metavar="PATH",
        help="File to log to. `none` turns file logging off.",
    )
    logging.add_argument(
        "--log-rotation",
        dest="logging.rotation",
        type=or_none(_count_or_text),
        metavar="WHEN",
        help="When to start a new file, such as `10 MB` or `1 day`, or `none`.",
    )
    logging.add_argument(
        "--log-retention",
        dest="logging.retention",
        type=or_none(_count_or_text),
        metavar="KEEP",
        help="How many old files to keep, or for how long, such as `7 days`, or `none`.",
    )
    return logging


def add_terminal_options(parser: argparse.ArgumentParser) -> argparse._ArgumentGroup:
    terminal = add_config_section(parser=parser, section="terminal")
    terminal.add_argument(
        "--color",
        dest="terminal.color",
        choices=get_args(ColorSetting),
        help="Color the output. `auto` does on a terminal, unless NO_COLOR is set.",
    )
    return terminal


def add_symbols_option(terminal: argparse._ArgumentGroup) -> None:
    terminal.add_argument(
        "--symbols",
        dest="terminal.symbols",
        choices=get_args(SymbolsSetting),
        help=(
            "What to draw borders, bullets and spinners with. `auto` uses Unicode if "
            "the terminal can show it."
        ),
    )


def add_log_traceback_variables_option(logging: argparse._ArgumentGroup) -> None:
    logging.add_argument(
        "--log-traceback-variables",
        dest="logging.log_traceback_variables",
        action=argparse.BooleanOptionalAction,
        help=(
            "Show the values of variables and of failed database queries in logged "
            "tracebacks, which can include passwords. Only for local debugging."
        ),
    )


def add_password_option(
    parser: argparse._ActionsContainer, flag: str, help: str, **kwargs: Any
) -> None:
    # A bare flag must not be followed by a positional argument, which argparse would
    # take as the password.
    parser.add_argument(
        flag,
        nargs="?",
        const=PASSWORD_FROM_INPUT,
        metavar="PASSWORD",
        help=f"{help} {PASSWORD_HELP}",
        **kwargs,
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
