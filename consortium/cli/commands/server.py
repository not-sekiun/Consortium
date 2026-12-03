import argparse

from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import EXIT_OK


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    server_parser = subparsers.add_parser(
        name="server",
        help="Start the Consortium server",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=format_argparse_epilog(
            epilog_str="""
            Examples:
                consortium server
                consortium server -d
            """,
        ),
    )
    server_parser.add_argument(
        "-s",
        "--server-config",
        help=(
            "Filepath of the server configuration file to use when starting the "
            "server. By default the configuration file from "
            "`data/server/server_config.json` is used."
        ),
        nargs="?",
        default=None,
    )
    server_parser.add_argument(
        "-l",
        "--logging-config",
        help=(
            "Filepath of the logging configuration file to use when starting the "
            "server. By default the configuration file from "
            "`data/server/logging_config.json` is used. A relative log file path "
            "set within the logging configuration file is resolved against the "
            "Consortium project root rather than the current working directory."
        ),
        nargs="?",
        default=None,
    )
    server_parser.add_argument(
        "-d",
        "--debug",
        help=(
            "Start the Consortium server in debug mode. This will log messages with "
            "severity DEBUG and higher. This flag overrides the log level that was set "
            "in the supplied logging configuration file."
        ),
        action="store_true",
    )
    server_parser.add_argument(
        "-r",
        "--reload",
        help=(
            "Start the server with framework reloading enabled. This will reload the "
            "server on file changes made to the listener, agents, plugins, and event "
            "hooks framework component directories (consortium/components/*) where "
            "custom framework components are loaded from."
        ),
        action="store_true",
    )

    server_parser.set_defaults(handler=handle)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.server import start_server

    start_server.main(arguments=arguments)
    return EXIT_OK
