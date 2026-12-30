from abc import ABC, abstractmethod
from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from pydantic import SecretStr

import consortium.client.client_singletons as client_singletons
from consortium.api.exceptions import ConsortiumAPIError
from consortium.client.client_config import load_client_config, pick_server
from consortium.client.client_session import ClientSession
from consortium.client.exceptions.client_session_exceptions import (
    BaseClientSessionError,
)
from consortium.client.exceptions.client_sessions_service_exceptions import (
    ClientSessionNotFoundError,
)
from consortium.client.exceptions.config_exceptions import ConfigLoadError
from consortium.client.models.context_models import (
    AnyContext,
    ConnectedContext,
    DisconnectedContext,
)
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    ExitClientSessionSignal,
    InterpreterSignal,
    SwitchClientSessionSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import (
    BaseCommand,
    BaseConnectedCommand,
    BaseDisconnectedCommand,
)
from consortium.client.ui.formatters import format_argparse_epilog
from consortium.client.ui.messages import print_error, print_info, print_success
from consortium.client.ui.progress import with_spinner
from consortium.client.utils.commands.arguments import add_full_id_argument
from consortium.client.utils.commands.client_sessions import (
    describe_client_session,
    disconnect_client_session,
    display_all_client_sessions,
    display_all_servers,
    display_client_session_info,
    rename_client_session,
    resolve_client_session_id,
)

client_sessions_service = client_singletons.client_sessions_service


class _BaseSessionCommand[TContext: AnyContext = AnyContext](
    BaseCommand[TContext], ABC
):
    name = "session"
    description = "Manage client sessions through its sub-commands"
    autocompletes = {
        "connect": Autocomplete.SERVER_NAME,
        "disconnect": Autocomplete.CLIENT_SESSION_ID,
        "info": Autocomplete.CLIENT_SESSION_ID,
        "interact": Autocomplete.CLIENT_SESSION_ID,
        "list": None,
        "describe": Autocomplete.CLIENT_SESSION_ID,
        "rename": Autocomplete.CLIENT_SESSION_ID,
        "servers": None,
    }
    # Sub-command ID help/nargs are class attributes so connected and disconnected
    # variants share the same sub-parser setup while differing on required IDs.
    client_session_id_nargs: str | None
    disconnect_help: str
    disconnect_client_session_id_help: str
    disconnect_epilog: str
    info_help: str
    info_client_session_id_help: str
    info_epilog: str
    describe_help: str
    describe_client_session_id_help: str
    describe_epilog: str
    rename_help: str
    rename_client_session_id_help: str
    rename_epilog: str

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_connect = subparsers.add_parser(
            "connect",
            help="Connect to a Consortium server, creating a new client session.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  session connect  # Connect to the first server of the client configuration.
                  session connect production  # Connect to a server of the client configuration by its name.
                  session connect production -u username  # Connect to it as another user.
                  session connect -c path/to/client_config.yaml  # Connect to the first server of another configuration file.
                  session connect -u username -p password -rh server.com -rp 1234  # Connect through manually provided connection details.
                  session connect -u username -p password -rh server.com -rp 1234 --tls  # Connect to a server that uses TLS.

                Connection flags override the details of the server in the
                configuration. When all four connection flags are supplied without a
                server name or a configuration file, only the flags are used.
                """,
            ),
        )
        parser_connect.add_argument(
            "server",
            help=(
                "Name of the server to connect to, as `session servers` lists it "
                "(defaults to the first one)."
            ),
            nargs="?",
            default=None,
        )
        parser_connect.add_argument(
            "-c",
            "--config",
            help=(
                "Filepath of a client configuration file to take the server from, "
                "instead of the one the client was started with."
            ),
            default=None,
            metavar="PATH",
        )
        parser_connect.add_argument(
            "-rh",
            "--remote-host",
            help="Remote host of the Consortium server to connect to.",
        )
        parser_connect.add_argument(
            "-rp",
            "--remote-port",
            help="Remote port of the Consortium server to connect to.",
            type=int,
        )
        parser_connect.add_argument(
            "--tls",
            help="Connect over HTTPS and WSS.",
            action="store_true",
        )
        parser_connect.add_argument(
            "--tls-ca-file",
            help=(
                "PEM file of the certificates to trust, such as the server's own "
                "self-signed one."
            ),
            metavar="PATH",
        )
        parser_connect.add_argument(
            "-u", "--username", help="Username of the account to login as."
        )
        parser_connect.add_argument(
            "-p",
            "--password",
            help="Password of the account to login with.",
            type=SecretStr,
        )

        parser_disconnect = subparsers.add_parser(
            "disconnect",
            help=self.disconnect_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.disconnect_epilog,
        )
        parser_disconnect.add_argument(
            "client_session_id",
            help=self.disconnect_client_session_id_help,
            nargs=self.client_session_id_nargs,
            default=None,
        )

        parser_info = subparsers.add_parser(
            "info",
            help=self.info_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.info_epilog,
        )
        parser_info.add_argument(
            "client_session_id",
            help=self.info_client_session_id_help,
            nargs=self.client_session_id_nargs,
            default=None,
        )
        parser_info.add_argument(
            "-p",
            "--password",
            help="Display the password of the client session.",
            action="store_true",
            default=False,
        )

        parser_interact = subparsers.add_parser(
            "interact",
            help="Interact with a client session by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  session interact 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_interact.add_argument(
            "client_session_id",
            help="ID of the client session to interact with.",
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List all client sessions along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  session list
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)

        parser_describe = subparsers.add_parser(
            "describe",
            help=self.describe_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.describe_epilog,
        )
        parser_describe.add_argument(
            "client_session_id",
            help=self.describe_client_session_id_help,
            nargs=self.client_session_id_nargs,
            default=None,
        )
        parser_describe.add_argument(
            "description",
            help="New description for the client session.",
        )

        parser_rename = subparsers.add_parser(
            "rename",
            help=self.rename_help,
            formatter_class=RawDescriptionHelpFormatter,
            epilog=self.rename_epilog,
        )
        parser_rename.add_argument(
            "client_session_id",
            help=self.rename_client_session_id_help,
            nargs=self.client_session_id_nargs,
            default=None,
        )
        parser_rename.add_argument(
            "name",
            help="New name for the client session.",
        )

        subparsers.add_parser(
            "servers",
            help="List the servers of the client configuration.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  session servers
                """,
            ),
        )

    @abstractmethod
    async def _resolve_client_session_id(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> str | None: ...

    @abstractmethod
    def _current_client_session(self, context: TContext) -> ClientSession | None: ...

    @with_spinner()
    async def _connect(
        self,
        username: str,
        password: SecretStr,
        remote_host: str,
        remote_port: int,
        use_tls: bool,
        tls_ca_file: str | None,
    ) -> ClientSession:
        return await client_sessions_service.create(
            username=username,
            password=password,
            remote_host=remote_host,
            remote_port=remote_port,
            use_tls=use_tls,
            tls_ca_file=tls_ca_file,
        )

    async def _handle_connect_sub_command(
        self,
        parsed_args: Namespace,
    ) -> InterpreterSignal:
        connection_details = {
            "username": parsed_args.username,
            "password": parsed_args.password,
            "remote_host": parsed_args.remote_host,
            "remote_port": parsed_args.remote_port,
        }
        config_path = parsed_args.config
        try:
            servers = (
                client_sessions_service.servers
                if config_path is None
                else load_client_config(path=config_path).servers
            )
            # Four details given by hand are a server of their own, which has nothing to
            # do with the first one of the configuration.
            is_manual = (
                config_path is None
                and parsed_args.server is None
                and None not in connection_details.values()
            )
            picked = (
                None
                if is_manual
                else pick_server(servers=servers, name=parsed_args.server)
            )
        except ConfigLoadError as exc:
            print_error(str(exc))
            return ContinueSignal()

        server_name, config_data = "", {}
        if picked is not None:
            server_name, server = picked
            config_data = server.model_dump()
        # With other details, it is not the server that the name stands for.
        if (
            any(value is not None for value in connection_details.values())
            or parsed_args.tls
            or parsed_args.tls_ca_file is not None
        ):
            server_name = ""

        connection_details = {
            name: value if value is not None else config_data.get(name)
            for name, value in connection_details.items()
        }
        tls_ca_file = (
            config_data.get("tls_ca_file")
            if parsed_args.tls_ca_file is None
            else parsed_args.tls_ca_file
        )
        missing_fields = [
            name
            for name, value in connection_details.items()
            if value is None or (isinstance(value, (str, SecretStr)) and not value)
        ]
        if tls_ca_file == "":
            missing_fields.append("tls_ca_file")
        if missing_fields:
            print_error(f"Missing connection details: {', '.join(missing_fields)}.")
            return ContinueSignal()

        try:
            client_session = await self._connect(
                **connection_details,
                use_tls=parsed_args.tls or config_data.get("use_tls", False),
                tls_ca_file=tls_ca_file,
            )
        except (BaseClientSessionError, ConsortiumAPIError) as exc:
            print_error(
                f"Failed to login to server at "
                f"{connection_details['remote_host']}:"
                f"{connection_details['remote_port']} as '{connection_details['username']}'.",
                exc=exc,
            )
            return ContinueSignal()

        client_session.name = server_name
        print_success(
            f"Connected to server {connection_details['remote_host']}:"
            f"{connection_details['remote_port']} as '{connection_details['username']}'"
        )
        print_info(f"New client session created: {client_session}")

        return ContinueSignal()

    async def _handle_disconnect_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        client_session_id = await self._resolve_client_session_id(
            parsed_args=parsed_args,
            context=context,
        )
        if client_session_id is None:
            return ContinueSignal()

        await disconnect_client_session(client_session_id=client_session_id)

        # Only the interpreter whose own client session was just disconnected has to be
        # torn down; every other client session can be disconnected in place.
        current_session = self._current_client_session(context)
        if current_session is not None and client_session_id == str(
            current_session.client_session_id
        ):
            return ExitClientSessionSignal()

        return ContinueSignal()

    async def _handle_info_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        client_session_id = await self._resolve_client_session_id(
            parsed_args=parsed_args,
            context=context,
        )
        if client_session_id is None:
            return ContinueSignal()
        current_session = self._current_client_session(context)
        await display_client_session_info(
            client_session_id=client_session_id,
            show_password=parsed_args.password,
            is_current_session=current_session is not None
            and str(client_session_id) == str(current_session.client_session_id),
        )

        return ContinueSignal()

    async def _handle_interact_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        client_session_id = await resolve_client_session_id(
            parsed_args.client_session_id
        )
        if client_session_id is None:
            return ContinueSignal()

        try:
            client_session = client_sessions_service.get(client_session_id)
        except ClientSessionNotFoundError as exc:
            print_error(str(exc))
            return ContinueSignal()

        if client_session is self._current_client_session(context):
            print_error(f"Already interacting with client session: {client_session}")
            return ContinueSignal()

        print_success(f"Interacting with client session: {client_session}")

        return SwitchClientSessionSignal(client_session=client_session)

    async def _handle_list_sub_command(
        self, parsed_args: Namespace
    ) -> InterpreterSignal:
        display_all_client_sessions(full_id=parsed_args.full_id)

        return ContinueSignal()

    async def _handle_describe_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        client_session_id = await self._resolve_client_session_id(
            parsed_args=parsed_args,
            context=context,
        )
        if client_session_id is None:
            return ContinueSignal()

        describe_client_session(
            client_session_id=client_session_id,
            description=parsed_args.description,
        )

        return ContinueSignal()

    async def _handle_rename_sub_command(
        self,
        parsed_args: Namespace,
        context: TContext,
    ) -> InterpreterSignal:
        client_session_id = await self._resolve_client_session_id(
            parsed_args=parsed_args,
            context=context,
        )
        if client_session_id is None:
            return ContinueSignal()

        rename_client_session(
            client_session_id=client_session_id,
            name=parsed_args.name,
        )

        return ContinueSignal()

    async def run(
        self,
        context: TContext,
    ) -> InterpreterSignal:
        parsed_args = context.parsed_args

        match parsed_args.sub_command:
            case "connect":
                return await self._handle_connect_sub_command(
                    parsed_args=parsed_args,
                )
            case "disconnect":
                return await self._handle_disconnect_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "interact":
                return await self._handle_interact_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "list":
                return await self._handle_list_sub_command(parsed_args=parsed_args)
            case "servers":
                display_all_servers()
                return ContinueSignal()
            case "describe":
                return await self._handle_describe_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "rename":
                return await self._handle_rename_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown session sub-command '{parsed_args.sub_command}'",
                )


class ConnectedSessionCommand(
    _BaseSessionCommand[ConnectedContext], BaseConnectedCommand
):
    epilog = format_argparse_epilog(
        """
        Examples:
          session connect
          session list
          session interact 123e4567-e89b-12d3-a456-426614174000
          session info
          session rename 123e4567-e89b-12d3-a456-426614174000 "New name"
          session describe 123e4567-e89b-12d3-a456-426614174000 "New description"
          session disconnect

        Notes:
          Every sub-command carries its own help, for example:
            session connect --help
        """,
    )
    client_session_id_nargs = "?"
    disconnect_help = (
        "Disconnect the current client session, or a specific client session by its ID."
    )
    disconnect_client_session_id_help = (
        "ID of the client session to disconnect (defaults to the current client "
        "session if not provided)."
    )
    disconnect_epilog = format_argparse_epilog(
        """
        Examples:
          session disconnect  # Disconnects the current client session if the client session ID is not specified.
          session disconnect 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    info_help = (
        "Display information for the current client session, or for a specific client "
        "session by its ID."
    )
    info_client_session_id_help = (
        "ID of the client session to display information for (defaults to the current "
        "client session if not provided)."
    )
    info_epilog = format_argparse_epilog(
        """
        Examples:
          session info  # Displays information for the current client session if the client session ID is not specified.
          session info -p  # Displays password
          session info 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    describe_help = (
        "Set the description of the current client session, or of a specific client "
        "session by its ID."
    )
    describe_client_session_id_help = (
        "ID of the client session whose description should be changed (defaults to the "
        "current client session if not provided)."
    )
    describe_epilog = format_argparse_epilog(
        """
        Examples:
          session describe "New description"  # Changes the description of the current client session if the client session ID is not specified.
          session describe 123e4567-e89b-12d3-a456-426614174000 "New description"
        """,
    )
    rename_help = (
        "Set the name of the current client session, or of a specific client session "
        "by its ID."
    )
    rename_client_session_id_help = (
        "ID of the client session to rename (defaults to the current client session if "
        "not provided)."
    )
    rename_epilog = format_argparse_epilog(
        """
        Examples:
          session rename "New name"  # Renames the current client session if the client session ID is not specified.
          session rename 123e4567-e89b-12d3-a456-426614174000 "New name"
        """,
    )

    async def _resolve_client_session_id(
        self,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> str | None:
        if parsed_args.client_session_id is not None:
            return await resolve_client_session_id(parsed_args.client_session_id)
        return str(context.client_session.client_session_id)

    def _current_client_session(self, context: ConnectedContext) -> ClientSession:
        return context.client_session


class DisconnectedSessionCommand(
    _BaseSessionCommand[DisconnectedContext], BaseDisconnectedCommand
):
    epilog = format_argparse_epilog(
        """
        Examples:
          session connect
          session list
          session interact 123e4567-e89b-12d3-a456-426614174000
          session info 123e4567-e89b-12d3-a456-426614174000
          session rename 123e4567-e89b-12d3-a456-426614174000 "New name"
          session describe 123e4567-e89b-12d3-a456-426614174000 "New description"
          session disconnect 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            session connect --help
        """,
    )
    # There is no current session while disconnected, so every sub-command that acts on
    # a session requires its ID explicitly.
    client_session_id_nargs = None
    disconnect_help = "Disconnect a client session by its ID."
    disconnect_client_session_id_help = "ID of the client session to disconnect."
    disconnect_epilog = format_argparse_epilog(
        """
        Examples:
          session disconnect 123e4567-e89b-12d3-a456-426614174000
        """,
    )
    info_help = "Display information for a client session by its ID."
    info_client_session_id_help = "ID of the client session to display information for."
    info_epilog = format_argparse_epilog(
        """
        Examples:
          session info 123e4567-e89b-12d3-a456-426614174000
          session info 123e4567-e89b-12d3-a456-426614174000 -p  # Displays password
        """,
    )
    describe_help = "Set the description of a client session by its ID."
    describe_client_session_id_help = (
        "ID of the client session whose description should be changed."
    )
    describe_epilog = format_argparse_epilog(
        """
        Examples:
          session describe 123e4567-e89b-12d3-a456-426614174000 "New description"
        """,
    )
    rename_help = "Set the name of a client session by its ID."
    rename_client_session_id_help = "ID of the client session to rename."
    rename_epilog = format_argparse_epilog(
        """
        Examples:
          session rename 123e4567-e89b-12d3-a456-426614174000 "New name"
        """,
    )

    async def _resolve_client_session_id(
        self,
        parsed_args: Namespace,
        context: DisconnectedContext,
    ) -> str | None:
        return await resolve_client_session_id(parsed_args.client_session_id)

    def _current_client_session(self, context: DisconnectedContext) -> None:
        return None
