import argparse

from consortium.cli.commands.common import (
    add_log_traceback_variables_option,
    add_logging_options,
    add_password_option,
    add_symbols_option,
    add_terminal_options,
    or_none,
    path_option,
    read_password_option,
)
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
                consortium client --server production
                consortium client --host 10.0.0.5 --username alice --password
            """,
        ),
    )
    client_parser.add_argument(
        "-c",
        "--client-config",
        help=(
            "Filepath of the client configuration file to use when starting the "
            "client. By default the configuration file from "
            "`data/client/client_config.yaml` is used."
        ),
        nargs="?",
        default=None,
    )
    _add_config_options(parser=client_parser)

    client_parser.set_defaults(handler=handle)


def _add_config_options(parser: argparse.ArgumentParser) -> None:
    # Not a config section: `servers` has any number of them, so these options are stored
    # under the name of the detail, and replace it in the server that is picked.
    connection = parser.add_argument_group(
        title="server settings",
        description=(
            "Pick the server to log in to at startup, and replace its details in the "
            "configuration file for this run. With no servers in the file, the options "
            "have to give all of its details."
        ),
        argument_default=argparse.SUPPRESS,
    )
    connection.add_argument(
        "--server",
        default=None,
        metavar="NAME",
        help=(
            "Name of the server in the configuration file to log in to. By default the "
            "first one."
        ),
    )
    connection.add_argument(
        "--username",
        metavar="USERNAME",
        help="Username to log in as.",
    )
    add_password_option(
        parser=connection,
        flag="--password",
        help="Password to log in with.",
    )
    connection.add_argument(
        "--host",
        dest="remote_host",
        metavar="HOST",
        help="Server address to connect to.",
    )
    connection.add_argument(
        "--port",
        dest="remote_port",
        type=int,
        metavar="PORT",
        help="Server port to connect to.",
    )
    connection.add_argument(
        "--tls",
        dest="use_tls",
        action=argparse.BooleanOptionalAction,
        help="Connect over HTTPS and WSS.",
    )
    connection.add_argument(
        "--tls-ca-file",
        type=or_none(path_option),
        metavar="PATH",
        help=(
            "PEM file of the certificates to trust, such as the server's own "
            "self-signed one, or `none` for the system's."
        ),
    )

    terminal = add_terminal_options(parser=parser)
    add_symbols_option(terminal=terminal)

    logging = add_logging_options(parser=parser)
    add_log_traceback_variables_option(logging=logging)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.client import start_client

    if hasattr(arguments, "password"):
        arguments.password = read_password_option(
            value=arguments.password, confirm_password=False
        )
    start_client.main(arguments=arguments)
    return EXIT_OK
