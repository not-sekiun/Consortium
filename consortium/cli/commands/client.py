import argparse

from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import EXIT_OK


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    client_parser = subparsers.add_parser(
        name="client",
        help="Start the Consortium client",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=format_argparse_epilog(
            epilog_str="""
            Examples:
                consortium client
                consortium client -d
            """,
        ),
    )
    client_parser.add_argument(
        "-c",
        "--client-config",
        help=(
            "Filepath of the client configuration file to use when starting the "
            "client. By default the configuration file from "
            "`data/client/client_config.json` is used."
        ),
        nargs="?",
        default=None,
    )
    client_parser.add_argument(
        "-l",
        "--logging-config",
        help=(
            "Filepath of the logging configuration file to use when starting the "
            "client. By default the configuration file from "
            "`data/client/logging_config.json` is used. A relative log file path "
            "set within the logging configuration file is resolved against the "
            "Consortium project root rather than the current working directory."
        ),
        nargs="?",
        default=None,
    )
    client_parser.add_argument(
        "-d",
        "--debug",
        help="Start the Consortium client in debug mode",
        action="store_true",
    )

    client_parser.set_defaults(handler=handle)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.client import start_client

    start_client.main(arguments=arguments)
    return EXIT_OK
