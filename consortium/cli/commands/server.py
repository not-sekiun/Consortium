import argparse
from typing import get_args

from consortium.cli.commands.common import (
    add_config_section,
    add_log_traceback_variables_option,
    add_logging_options,
    add_password_option,
    add_terminal_options,
    or_none,
    path_option,
    read_password_option,
)
from consortium.cli.main import format_argparse_epilog
from consortium.cli.output import EXIT_OK, CLIUsageError
from consortium.server.models.extension_models import ExtensionType

IN_MEMORY_DATABASE_URL = "sqlite+aiosqlite:///:memory:"
_ADMIN_PASSWORD_SETTING = "server.database.in_memory_admin.password"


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
            "`data/server/server_config.yaml` is used."
        ),
        nargs="?",
        default=None,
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
    _add_config_options(parser=server_parser)

    server_parser.set_defaults(handler=handle)


def _add_config_options(parser: argparse.ArgumentParser) -> None:
    server = add_config_section(parser=parser, section="server")
    server.add_argument(
        "--host",
        dest="server.local_host",
        metavar="HOST",
        help="Address to bind to.",
    )
    server.add_argument(
        "--port",
        dest="server.local_port",
        type=int,
        metavar="PORT",
        help="Port to bind to.",
    )
    server.add_argument(
        "--whitelist",
        dest="server.remote_host_whitelist",
        action="append",
        metavar="HOST",
        help="An IP address or subnet allowed to connect; repeat for each.",
    )
    server.add_argument(
        "--blacklist",
        dest="server.remote_host_blacklist",
        action="append",
        metavar="HOST",
        help="An IP address or subnet refused a connection; repeat for each.",
    )
    server.add_argument(
        "--server-header",
        dest="server.server_header",
        type=or_none(str),
        metavar="HEADER",
        help="Value of the Server response header, or `none` to send none.",
    )
    server.add_argument(
        "--rate-limiting",
        dest="server.rate_limiting",
        action=argparse.BooleanOptionalAction,
        help="Limit how often an address can log in and ask for websocket tickets.",
    )
    server.add_argument(
        "--api-docs",
        dest="server.api_docs",
        choices=("public", "authorized", "local", "none"),
        help=(
            "Who can open the API docs (/docs, /redoc and /openapi.json): anyone, "
            "anyone who sends the token of a login, only this machine, or no one."
        ),
    )
    server.add_argument(
        "--disable-extensions",
        dest="server.extensions.disabled_types",
        action="append",
        choices=(*get_args(ExtensionType), "all"),
        metavar="TYPE",
        help=(
            "A type of extension not to load: "
            + ", ".join(get_args(ExtensionType))
            + ", or all of them; repeat for each type."
        ),
    )

    ssl = add_config_section(parser=parser, section="server.ssl")
    ssl.add_argument(
        "--ssl-keyfile",
        dest="server.ssl.keyfile",
        type=or_none(path_option),
        metavar="PATH",
        help="TLS private key file, or `none`.",
    )
    ssl.add_argument(
        "--ssl-certfile",
        dest="server.ssl.certfile",
        type=or_none(path_option),
        metavar="PATH",
        help="TLS certificate file, or `none`.",
    )

    sessions = add_config_section(parser=parser, section="server.sessions")
    sessions.add_argument(
        "--session-lifetime-hours",
        dest="server.sessions.lifetime_hours",
        type=float,
        metavar="HOURS",
        help="End a session this many hours after its login.",
    )

    grpc = add_config_section(parser=parser, section="server.grpc")
    grpc.add_argument(
        "--grpc",
        dest="server.grpc.enabled",
        action=argparse.BooleanOptionalAction,
        help="Let remote providers connect, which build agents outside the server.",
    )
    grpc.add_argument(
        "--grpc-host",
        dest="server.grpc.local_host",
        metavar="HOST",
        help="Address that remote providers connect to.",
    )
    grpc.add_argument(
        "--grpc-port",
        dest="server.grpc.local_port",
        type=int,
        metavar="PORT",
        help="Port that remote providers connect to.",
    )
    grpc.add_argument(
        "--grpc-heartbeat-timeout-seconds",
        dest="server.grpc.heartbeat_timeout_seconds",
        type=float,
        metavar="SECONDS",
        help="Disconnect a remote provider that sends nothing for this long.",
    )
    grpc.add_argument(
        "--grpc-max-payload-bytes",
        dest="server.grpc.max_payload_bytes",
        type=int,
        metavar="BYTES",
        help="Largest payload that a remote provider can upload.",
    )

    grpc_ssl = add_config_section(parser=parser, section="server.grpc.ssl")
    grpc_ssl.add_argument(
        "--grpc-ssl-keyfile",
        dest="server.grpc.ssl.keyfile",
        type=or_none(path_option),
        metavar="PATH",
        help="TLS private key file for remote providers, or `none`.",
    )
    grpc_ssl.add_argument(
        "--grpc-ssl-certfile",
        dest="server.grpc.ssl.certfile",
        type=or_none(path_option),
        metavar="PATH",
        help="TLS certificate file for remote providers, or `none`.",
    )
    grpc_ssl.add_argument(
        "--grpc-ssl-client-ca-file",
        dest="server.grpc.ssl.client_ca_file",
        type=or_none(path_option),
        metavar="PATH",
        help=(
            "Certificate of the authority that signs the certificates of remote "
            "providers, or `none`. Used by the auth mode `mtls`."
        ),
    )

    grpc_auth = add_config_section(parser=parser, section="server.grpc.auth")
    grpc_auth.add_argument(
        "--grpc-auth-mode",
        dest="server.grpc.auth.mode",
        choices=("none", "token", "mtls"),
        help="How remote providers authenticate.",
    )
    grpc_auth.add_argument(
        "--grpc-auth-token",
        dest="server.grpc.auth.token",
        type=or_none(str),
        metavar="TOKEN",
        help=(
            "Token that remote providers send with the auth mode `token`, or `none`. A "
            "value given here is visible in shell history and process listings."
        ),
    )

    database = add_config_section(parser=parser, section="server.database")
    database.add_argument(
        "-db",
        "--database",
        dest="server.database.url",
        nargs="?",
        const=IN_MEMORY_DATABASE_URL,
        metavar="URL",
        help=(
            "SQLAlchemy async database URL. Takes precedence over "
            "CONSORTIUM_DATABASE_URL. With no URL, the server uses an in-memory "
            "database whose data is discarded when it stops."
        ),
    )
    database.add_argument(
        "--admin-username",
        dest="server.database.in_memory_admin.username",
        metavar="USERNAME",
        help=(
            "Username of the ADMIN account created in an in-memory database. Has no "
            "effect on a persistent one."
        ),
    )
    add_password_option(
        parser=database,
        flag="--admin-password",
        help="Password of the ADMIN account created in an in-memory database.",
        dest=_ADMIN_PASSWORD_SETTING,
    )

    add_terminal_options(parser=parser)

    logging = add_logging_options(parser=parser)
    logging.add_argument(
        "--log-secrets",
        dest="logging.log_secrets",
        action=argparse.BooleanOptionalAction,
        help="Log session identifiers unmasked. Only for local debugging.",
    )
    add_log_traceback_variables_option(logging=logging)


def handle(arguments: argparse.Namespace) -> int:
    from consortium.server import start_server
    from consortium.server.server_reloader import is_started_by_reloader

    if is_started_by_reloader():
        arguments.reload = False
    # A password given on the command line is checked before the sync, which can
    # install packages and restart the server; one read from standard input after.
    admin_password = vars(arguments).get(_ADMIN_PASSWORD_SETTING)
    _check_admin_password_length(password=admin_password)
    start_server.sync_extension_dependencies(arguments=arguments)
    # With --reload, the server subprocess parses these same arguments and reads the
    # password itself.
    if admin_password is not None and not arguments.reload:
        admin_password = read_password_option(
            value=admin_password, confirm_password=True
        )
        setattr(arguments, _ADMIN_PASSWORD_SETTING, admin_password)
        _check_admin_password_length(password=admin_password)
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
