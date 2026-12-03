import argparse
import sys
import textwrap

from consortium.cli.output import EXIT_CANCELLED, EXIT_OK, CLIError, print_error


def format_argparse_epilog(epilog_str: str) -> str:
    return textwrap.dedent(epilog_str) + " "


def run(argv: list[str] | None = None) -> int:
    from consortium.cli.commands import client, server

    try:
        parser = argparse.ArgumentParser(
            prog="consortium",
            description="Start the consortium server or client",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                epilog_str="""
                Examples:
                    consortium server -h
                    consortium client -h
                """,
            ),
        )
        subparsers = parser.add_subparsers(
            help="Commands for invoking either the server or client",
            dest="command",
        )
        server.register_parser(subparsers=subparsers)
        client.register_parser(subparsers=subparsers)
        arguments = parser.parse_args(args=argv)
        if arguments.command is None:
            parser.print_help()
            return EXIT_OK
        return arguments.handler(arguments=arguments)
    except KeyboardInterrupt:
        return EXIT_CANCELLED
    except CLIError as error:
        print_error(message=str(error))
        return error.exit_code


def main(argv: list[str] | None = None) -> None:
    sys.exit(run(argv=argv))
