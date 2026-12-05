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


def run(argv: list[str] | None = None) -> int:
    from consortium.cli.commands import account, client, component, repo, server

    try:
        command_arguments = sys.argv[1:] if argv is None else argv
        parser_class = (
            CLIArgumentParser
            if command_arguments and command_arguments[0] not in ("server", "client")
            else argparse.ArgumentParser
        )
        parser = parser_class(
            prog="consortium",
            description="Run the Consortium server or client, browse components, and manage local repositories and user accounts.",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                epilog_str="""
                Examples:
                    consortium server --help
                    consortium client --help
                    consortium component
                    consortium component list --json
                    consortium repo
                    consortium repo list --json
                    consortium account list --json
                    consortium account create alice --role OPERATOR --password-stdin
                """,
            ),
        )
        subparsers = parser.add_subparsers(
            help="Commands for the server, client, components, repositories, and accounts",
            dest="command",
        )
        server.register_parser(subparsers=subparsers)
        client.register_parser(subparsers=subparsers)
        component.register_parser(subparsers=subparsers)
        repo.register_parser(subparsers=subparsers)
        account.register_parser(subparsers=subparsers)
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
        if argv and argv[0] not in ("server", "client") and "--json" in argv:
            from consortium.cli.output import emit_json

            emit_json(ok=False, errors=[{"message": str(error)}])
            return error.exit_code
        print_error(message=str(error))
        return error.exit_code


def main(argv: list[str] | None = None) -> None:
    sys.exit(run(argv=argv))
