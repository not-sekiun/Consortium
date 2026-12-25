import argparse
import sys
import textwrap

from consortium.cli.commands.common import CLIArgumentParser
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_OK,
    CLIError,
    print_error,
)


def format_argparse_epilog(epilog_str: str) -> str:
    return textwrap.dedent(epilog_str) + " "


def _supports_json_errors(
    subparsers: argparse._SubParsersAction, argv: list[str]
) -> bool:
    # Emit a JSON error only when the deepest subcommand named in argv defines --json,
    # so `--json` on the root, `server`, `client` or `browse` gets plain text errors.
    if "--json" not in argv:
        return False
    choices = subparsers.choices
    parser: argparse.ArgumentParser | None = None
    for token in argv:
        if token not in choices:
            break
        parser = choices[token]
        nested = parser._subparsers
        choices = nested._group_actions[0].choices if nested is not None else {}
    return parser is not None and "--json" in parser._option_string_actions


def run(argv: list[str] | None = None) -> int:
    from consortium.cli.commands import (
        account,
        client,
        extension,
        harness,
        repo,
        role,
        server,
    )

    subparsers: argparse._SubParsersAction | None = None
    try:
        command_arguments = sys.argv[1:] if argv is None else argv
        parser_class = (
            CLIArgumentParser
            if command_arguments
            and command_arguments[0] not in ("server", "client", "harness")
            else argparse.ArgumentParser
        )
        parser = parser_class(
            prog="consortium",
            description="Run the Consortium server, client, or harness, browse extensions, and manage local repositories, user accounts and roles.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                epilog_str="""
                Examples:
                    consortium server --help
                    consortium client --help
                    consortium harness --help
                    consortium extension
                    consortium extension list --json
                    consortium repo
                    consortium repo list --json
                    consortium account list --json
                    consortium account create alice --role OPERATOR --password
                    consortium role create AUDITOR --permission READ_ALL_AGENTS
                """,
            ),
        )
        subparsers = parser.add_subparsers(
            help="Commands for the server, client, harness, extensions, repositories, accounts and roles",
            dest="command",
        )
        server.register_parser(subparsers=subparsers)
        client.register_parser(subparsers=subparsers)
        harness.register_parser(subparsers=subparsers)
        extension.register_parser(subparsers=subparsers)
        repo.register_parser(subparsers=subparsers)
        account.register_parser(subparsers=subparsers)
        role.register_parser(subparsers=subparsers)
        arguments = parser.parse_args(args=argv)
        if arguments.command is None:
            parser.print_help()
            return EXIT_OK
        return arguments.handler(arguments=arguments)
    except KeyboardInterrupt:
        return EXIT_CANCELLED
    except CLIError as error:
        if argv is None:
            argv = sys.argv[1:]
        if subparsers is not None and _supports_json_errors(
            subparsers=subparsers, argv=argv
        ):
            from consortium.cli.output import emit_json

            emit_json(ok=False, errors=[{"message": str(error)}])
            return error.exit_code
        print_error(message=str(error))
        return error.exit_code


def main(argv: list[str] | None = None) -> None:
    # Output to a file or a pipe can have an encoding that lacks a character of a name.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(run(argv=argv))
