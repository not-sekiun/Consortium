import argparse

from consortium.cli.commands.common import add_password_option, read_password_option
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
    overrides = client_parser.add_argument_group(
        title="client configuration overrides",
        description="Each option replaces the matching field of the client configuration file.",
    )
    overrides.add_argument(
        "--username", default=None, help="Username to log in as (username)."
    )
    add_password_option(
        parser=overrides, flag="--password", help="Password to log in with (password)."
    )
    overrides.add_argument(
        "--host", default=None, help="Server address to connect to (remote_host)."
    )
    overrides.add_argument(
        "--port",
        type=int,
        default=None,
        help="Server port to connect to (remote_port).",
    )
    overrides.add_argument(
        "--tls",
        action="store_true",
        default=None,
        help="Connect over HTTPS and WSS (use_tls).",
    )
    overrides.add_argument(
        "--tls-ca-file",
        default=None,
        metavar="PATH",
        help="PEM file of the certificates to trust, such as the server's own "
        "self-signed one (tls_ca_file).",
    )

    client_parser.set_defaults(handler=handle)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.client import start_client

    arguments.password = read_password_option(
        value=arguments.password, confirm_password=False
    )
    start_client.main(arguments=arguments)
    return EXIT_OK
