from argparse import ArgumentParser, ArgumentTypeError, Namespace
from typing import Any, get_args


# For every command that lists things with an ID.
def add_full_id_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        "-f",
        "--full-id",
        help="Show whole IDs instead of their first 8 characters.",
        action="store_true",
    )


def positive_int(value: str) -> int:
    # argparse type callable that accepts only integers strictly greater than zero.
    # Used for --limit style arguments where zero or negative values are meaningless
    # and would otherwise be rejected server-side with a less helpful error.
    try:
        parsed_value = int(value)
    except ValueError:
        raise ArgumentTypeError(f"'{value}' is not a valid integer.") from None

    if parsed_value <= 0:
        raise ArgumentTypeError(f"'{value}' must be a positive integer greater than 0.")

    return parsed_value


# For the commands that list what a server returns. The server does the searching, sorting
# and limiting.
def add_search_argument(parser: ArgumentParser, searched_fields: str) -> None:
    parser.add_argument(
        "--search",
        help=f"Only list those with this text in their {searched_fields}, ignoring case.",
        metavar="TEXT",
        default=None,
    )


# `sort_type` is the `Literal` of the values the server takes, its default first. argparse
# cannot take `-name` as the value of `--sort`, so `--reverse` asks for the `-` ones.
def add_sort_arguments(parser: ArgumentParser, sort_type: Any) -> None:
    fields = [value for value in get_args(sort_type) if not value.startswith("-")]
    parser.add_argument(
        "--sort",
        help=f"Order by this field, ascending (default: {fields[0]}).",
        choices=fields,
        default=None,
    )
    parser.add_argument(
        "--reverse",
        help="List in the opposite order.",
        action="store_true",
    )


def get_sort_value(parsed_args: Namespace, sort_type: Any) -> Any:
    if not parsed_args.reverse:
        return parsed_args.sort
    return f"-{parsed_args.sort or get_args(sort_type)[0]}"


def add_limit_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--limit",
        help="List at most this many, up to 1000.",
        type=positive_int,
        metavar="N",
        default=None,
    )


def add_yes_argument(parser: ArgumentParser) -> None:
    parser.add_argument(
        "--yes",
        help="Do not ask for confirmation.",
        action="store_true",
        default=False,
    )
