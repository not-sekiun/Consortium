import argparse

from consortium.cli.commands.common import (
    add_config_section,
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

_PASSWORD_SETTING = "connection.password"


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
    connection = add_config_section(parser=parser, section="connection")
    connection.add_argument(
        "--username",
        dest="connection.username",
        metavar="USERNAME",
        help="Username to log in as.",
    )
    add_password_option(
        parser=connection,
        flag="--password",
        help="Password to log in with.",
        dest=_PASSWORD_SETTING,
    )
    connection.add_argument(
        "--host",
        dest="connection.remote_host",
        metavar="HOST",
        help="Server address to connect to.",
    )
    connection.add_argument(
        "--port",
        dest="connection.remote_port",
        type=int,
        metavar="PORT",
        help="Server port to connect to.",
    )
    connection.add_argument(
        "--tls",
        dest="connection.use_tls",
        action=argparse.BooleanOptionalAction,
        help="Connect over HTTPS and WSS.",
    )
    connection.add_argument(
        "--tls-ca-file",
        dest="connection.tls_ca_file",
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

    if hasattr(arguments, _PASSWORD_SETTING):
        password = read_password_option(
            value=getattr(arguments, _PASSWORD_SETTING), confirm_password=False
        )
        setattr(arguments, _PASSWORD_SETTING, password)
    start_client.main(arguments=arguments)
    return EXIT_OK
