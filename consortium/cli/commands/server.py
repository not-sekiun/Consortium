import argparse
from typing import get_args

from consortium.cli.commands.common import add_password_option, read_password_option
from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import EXIT_OK, CLIUsageError
from consortium.server.models.extension_models import ExtensionType

IN_MEMORY_DATABASE_URL = "sqlite+aiosqlite:///:memory:"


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
            "server on file changes made anywhere under the extensions directory "
            "(consortium/extensions), where framework extensions are loaded from."
        ),
        action="store_true",
    )
    _add_config_override_options(parser=server_parser)
    in_memory = server_parser.add_argument_group(
        title="in-memory database",
        description=(
            "An in-memory database starts empty every time, so the server creates an "
            "ADMIN account in it, admin/admin unless these options say otherwise. They "
            "have no effect on a persistent database."
        ),
    )
    in_memory.add_argument(
        "--admin-username",
        default=None,
        metavar="USERNAME",
        help="Username of the account created in an in-memory database.",
    )
    add_password_option(
        parser=in_memory,
        flag="--admin-password",
        help="Password of the account created in an in-memory database.",
    )

    server_parser.set_defaults(handler=handle)


def _add_config_override_options(parser: argparse.ArgumentParser) -> None:
    overrides = parser.add_argument_group(
        title="server configuration overrides",
        description=(
            "Each option replaces the matching field of the server configuration file. "
            "--database also takes precedence over CONSORTIUM_DATABASE_URL."
        ),
    )
    overrides.add_argument(
        "--host", default=None, help="Address to bind to (local_host)."
    )
    overrides.add_argument(
        "--port", type=int, default=None, help="Port to bind to (local_port)."
    )
    overrides.add_argument(
        "--whitelist",
        action="append",
        default=None,
        metavar="HOST",
        help=(
            "A remote host allowed to connect; repeat for each host "
            "(remote_host_whitelist)."
        ),
    )
    overrides.add_argument(
        "--blacklist",
        action="append",
        default=None,
        metavar="HOST",
        help=(
            "A remote host refused a connection; repeat for each host "
            "(remote_host_blacklist)."
        ),
    )
    overrides.add_argument(
        "--server-header",
        default=None,
        metavar="HEADER",
        help="Value of the Server response header (server_header).",
    )
    overrides.add_argument(
        "--ssl-keyfile",
        default=None,
        metavar="PATH",
        help="TLS private key file (ssl_keyfile).",
    )
    overrides.add_argument(
        "--ssl-certfile",
        default=None,
        metavar="PATH",
        help="TLS certificate file (ssl_certfile).",
    )
    overrides.add_argument(
        "-db",
        "--database",
        nargs="?",
        const=IN_MEMORY_DATABASE_URL,
        default=None,
        metavar="URL",
        help=(
            "SQLAlchemy async database URL (database). With no URL, the server uses an "
            "in-memory database whose data is discarded when it stops."
        ),
    )
    overrides.add_argument(
        "--disable-extensions",
        action="append",
        default=None,
        choices=(*get_args(ExtensionType), "all"),
        metavar="TYPE",
        help=(
            "A type of extension not to load: plugin, event-hook, listener, agent, or "
            "all of them; repeat for each type (disabled_extension_types)."
        ),
    )


def handle(arguments: argparse.Namespace) -> int:
    from consortium.server import start_server

    # A password given on the command line is checked before the sync, which can
    # install packages and restart the server; one read from standard input after.
    _check_admin_password_length(password=arguments.admin_password)
    start_server.sync_extension_dependencies(arguments=arguments)
    # With --reload, the server subprocess parses these same arguments and reads the
    # password itself.
    if not arguments.reload:
        arguments.admin_password = read_password_option(
            value=arguments.admin_password, confirm_password=True
        )
    _check_admin_password_length(password=arguments.admin_password)
    start_server.main(arguments=arguments)
    return EXIT_OK


def _check_admin_password_length(password: object) -> None:
    # Login refuses longer passwords, so an admin account with one could never log in.
    from consortium.api.models.user_account_models import MAX_PASSWORD_LENGTH

    if isinstance(password, str) and len(password) > MAX_PASSWORD_LENGTH:
        raise CLIUsageError(
            f"The admin password is too long (the maximum is {MAX_PASSWORD_LENGTH} "
            "characters)."
        )
