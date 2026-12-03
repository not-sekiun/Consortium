import argparse
import sys
import textwrap

from consortium.cli.output import EXIT_CANCELLED, EXIT_OK, CLIError, print_error


def format_argparse_epilog(epilog_str: str) -> str:
    return textwrap.dedent(epilog_str) + " "


def run(argv: list[str] | None = None) -> int:
    from consortium.cli.commands import client, component, server

    try:
        parser = argparse.ArgumentParser(
            prog="consortium",
            description="Start the consortium server or client, or manage components",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                epilog_str="""
                Examples:
                    consortium server -h
                    consortium client -h
                    consortium component -h
                """,
            ),
        )
        subparsers = parser.add_subparsers(
            help="Commands for the server, client, and components",
            dest="command",
        )
        server.register_parser(subparsers=subparsers)
        client.register_parser(subparsers=subparsers)
        component.register_parser(subparsers=subparsers)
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
