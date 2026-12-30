from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from pydantic import SecretStr
from rich.table import Table
from rich.text import Text

from consortium.api.exceptions import (
    RestAPIConnectionError,
    RestAPIError,
)
from consortium.api.models.user_account_models import (
    UserAccountModel,
    UserAccountSort,
)
from consortium.api.rest import RestAPI
from consortium.client.models.context_models import ConnectedContext
from consortium.client.models.interpreter_signal_models import (
    ContinueSignal,
    InterpreterSignal,
)
from consortium.client.repl_interface.autocompletes import Autocomplete
from consortium.client.repl_interface.base_command import BaseConnectedCommand
from consortium.client.ui.console import console
from consortium.client.ui.formatters import (
    format_argparse_epilog,
    format_role_str_with_color,
)
from consortium.client.ui.messages import print_error, print_success, print_warning
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.resource_ids import is_id_or_prefix, resolve_id


class UserAccountCommand(BaseConnectedCommand):
    name = "user_account"
    description = "Manage user accounts through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          user_account list
          user_account info
          user_account info 123e4567-e89b-12d3-a456-426614174000
          user_account create alice secretpass OPERATOR
          user_account update -u new_username
          user_account update -o oldpass -p newpass
          user_account update 123e4567-e89b-12d3-a456-426614174000 -r ADMIN
          user_account delete 123e4567-e89b-12d3-a456-426614174000
          user_account logout 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            user_account update --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": Autocomplete.USER_ACCOUNT_ID,
        "create": None,
        "update": Autocomplete.USER_ACCOUNT_ID,
        "delete": Autocomplete.USER_ACCOUNT_ID,
        "logout": Autocomplete.USER_ACCOUNT_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List all user accounts along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account list
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(parser=parser_list, searched_fields="username")
        add_sort_arguments(parser=parser_list, sort_type=UserAccountSort)
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help=(
                "Display information for the current user's account, or for a specific "
                "user account by its ID."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account info  # Displays information for the current user's account if the ID is not specified.
                  user_account info 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_info.add_argument(
            "user_account_id",
            help=(
                "ID of the user account to display information for (defaults to the "
                "current user's account if not provided)."
            ),
            nargs="?",
            default=None,
        )

        parser_create = subparsers.add_parser(
            "create",
            help="Create a new user account.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account create alice secretpass OPERATOR
                  user_account create bob secretpass ADMIN
                  user_account create viewer secretpass SPECTATOR
                """,
            ),
        )
        parser_create.add_argument(
            "username",
            help="Username for the new user account.",
        )
        parser_create.add_argument(
            "password",
            help="Password for the new user account.",
            type=SecretStr,
        )
        parser_create.add_argument(
            "role",
            help="Name or ID of the role to assign to the new user account.",
        )

        parser_update = subparsers.add_parser(
            "update",
            help=(
                "Update the current user's account, or a specific user account by its "
                "ID."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account update -u new_username
                  user_account update -o oldpass -p newpass
                  user_account update 123e4567-e89b-12d3-a456-426614174000 -u alice -r ADMIN
                  user_account update 123e4567-e89b-12d3-a456-426614174000 -p newpass

                Notes:
                  When updating your own account without specifying a user account ID,
                  --old-password is required alongside --password, and --role cannot be
                  changed.
                """,
            ),
        )
        parser_update.add_argument(
            "user_account_id",
            help=(
                "ID of the user account to update (defaults to the current user's "
                "account if not provided)."
            ),
            nargs="?",
            default=None,
        )
        parser_update.add_argument(
            "-u",
            "--username",
            help="New username for the user account.",
            default=None,
        )
        parser_update.add_argument(
            "-p",
            "--password",
            help="New password for the user account.",
            type=SecretStr,
            default=None,
        )
        parser_update.add_argument(
            "-o",
            "--old-password",
            help=(
                "Current password (required when changing your own password without "
                "specifying a user account ID)."
            ),
            type=SecretStr,
            default=None,
        )
        parser_update.add_argument(
            "-r",
            "--role",
            help=(
                "Name or ID of the new role for the user account (requires specifying "
                "a user account ID)."
            ),
            default=None,
        )

        parser_delete = subparsers.add_parser(
            "delete",
            help="Delete a user account by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account delete 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_delete.add_argument(
            "user_account_id",
            help="ID of the user account to delete.",
        )

        parser_logout = subparsers.add_parser(
            "logout",
            help="Force log out all active sessions for a user account by its ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user_account logout 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_logout.add_argument(
            "user_account_id",
            help="ID of the user account to log out.",
        )

    @staticmethod
    def _invalidate_user_accounts_completion(context: ConnectedContext) -> None:
        # User accounts do not yet emit websocket lifecycle events, so mark the
        # cached completion source dirty after local mutations.
        completion_store = getattr(context.client_session, "completion_store", None)
        if completion_store is not None:
            completion_store.invalidate(Autocomplete.USER_ACCOUNT_ID)

    # Passwords stay masked in the parsed arguments until the API call that sends them.
    @staticmethod
    def _reveal_password(password: SecretStr | None) -> str | None:
        return None if password is None else password.get_secret_value()

    @staticmethod
    def _sync_session_credentials(
        context: ConnectedContext,
        updated_account: UserAccountModel,
        password: SecretStr | None,
    ) -> None:
        # A successful update is atomic on the server, so the password this client sent
        # is now the account's password. It is never read back from the response, which
        # stops carrying one once passwords are hashed.
        client_session = context.client_session
        client_session.update_credentials(
            username=updated_account.username,
            password=password if password is not None else client_session.password,
        )

    @staticmethod
    def _warn_password_change_outcome_unknown() -> None:
        # The request may have been committed before the connection dropped, and the
        # server cannot be asked afterwards without the credential in question.
        print_warning(
            "The connection was lost before the server replied, so the password change "
            "may or may not have been applied. If reconnecting with the old password "
            "fails, use the new one."
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        accounts = await context.client_session.rest_api.get_all_user_accounts(
            search=parsed_args.search,
            sort=get_sort_value(parsed_args=parsed_args, sort_type=UserAccountSort),
            limit=parsed_args.limit,
        )

        table = Table(title="User Accounts", highlight=True)
        add_id_column(table=table)
        table.add_column("Username")
        table.add_column("Role")
        for account in accounts:
            add_table_row(
                table,
                create_id_cell(
                    resource_id=account.user_account_id, full_id=parsed_args.full_id
                ),
                account.username,
                Text.from_markup(
                    format_role_str_with_color(role=account.role.name),
                    emoji=False,
                ),
            )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_info_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        if parsed_args.user_account_id is None:
            account = await rest_api.get_own_user_account()
        else:
            account = await rest_api.get_user_account(
                user_account_id=parsed_args.user_account_id,
            )

        table = Table(title="User Account Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "User Account ID", account.user_account_id)
        add_table_row(table, "Username", account.username)
        add_table_row(
            table,
            "Role",
            Text.from_markup(
                format_role_str_with_color(role=account.role.name),
                emoji=False,
            ),
        )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _resolve_role_id(rest_api: RestAPI, role: str) -> str | None:
        # Accepts a role name or ID; prints the available roles when it is neither.
        roles = await rest_api.get_all_roles()
        for candidate in roles:
            if role == candidate.name:
                return str(candidate.role_id)
        if is_id_or_prefix(role):
            return await resolve_id(
                typed_id=role,
                list_method=rest_api.get_all_roles,
                id_field="role_id",
                kind="role",
            )
        available = ", ".join(candidate.name for candidate in roles) or "none"
        print_error(f"Unknown role '{role}'. Available roles: {available}.")
        return None

    @classmethod
    async def _handle_create_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        role_id = await cls._resolve_role_id(rest_api=rest_api, role=parsed_args.role)
        if role_id is None:
            return ContinueSignal()
        account = await rest_api.create_user_account(
            username=parsed_args.username,
            password=parsed_args.password.get_secret_value(),
            role_id=role_id,
        )
        cls._invalidate_user_accounts_completion(context)
        print_success(
            f"Created user account '{account.username}' "
            f"({account.user_account_id}) with role '{account.role.name}'"
        )

        return ContinueSignal()

    @classmethod
    async def _handle_update_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        if (
            parsed_args.user_account_id is not None
            and parsed_args.old_password is not None
        ):
            print_error(
                "--old-password is only used when updating your own account "
                "without specifying a user account ID."
            )
            return ContinueSignal()

        if (
            parsed_args.username is None
            and parsed_args.password is None
            and parsed_args.role is None
        ):
            if parsed_args.old_password is not None:
                print_error("--password is required when --old-password is provided.")
            else:
                print_error(
                    "At least one field to update must be specified "
                    "(--username, --password, or --role)."
                )
            return ContinueSignal()

        if parsed_args.user_account_id is None:
            if parsed_args.role is not None:
                print_error(
                    "Cannot update role when updating your own account without "
                    "specifying a user account ID."
                )
                return ContinueSignal()
            if parsed_args.password is not None and parsed_args.old_password is None:
                print_error(
                    "--old-password is required when updating your own password."
                )
                return ContinueSignal()
            if parsed_args.old_password is not None and parsed_args.password is None:
                print_error("--password is required when --old-password is provided.")
                return ContinueSignal()

            try:
                updated_account = await rest_api.update_own_user_account(
                    username=parsed_args.username,
                    old_password=cls._reveal_password(
                        password=parsed_args.old_password
                    ),
                    new_password=cls._reveal_password(password=parsed_args.password),
                )
            except RestAPIConnectionError:
                if parsed_args.password is not None:
                    cls._warn_password_change_outcome_unknown()
                raise
            cls._sync_session_credentials(
                context, updated_account, password=parsed_args.password
            )
        else:
            role_id = None
            if parsed_args.role is not None:
                role_id = await cls._resolve_role_id(
                    rest_api=rest_api, role=parsed_args.role
                )
                if role_id is None:
                    return ContinueSignal()
            try:
                updated_account = await rest_api.update_user_account(
                    user_account_id=parsed_args.user_account_id,
                    username=parsed_args.username,
                    password=cls._reveal_password(password=parsed_args.password),
                    role_id=role_id,
                )
            except RestAPIConnectionError:
                if parsed_args.password is not None:
                    cls._warn_password_change_outcome_unknown()
                raise
            # If an admin updated their own account by ID, sync local session
            # credentials so the toolbar, session info, and reconnects stay accurate.
            if parsed_args.username is not None or parsed_args.password is not None:
                try:
                    own_account = await rest_api.get_own_user_account()
                except RestAPIError:
                    own_account = None
                if (
                    own_account is not None
                    and own_account.user_account_id == updated_account.user_account_id
                ):
                    cls._sync_session_credentials(
                        context, updated_account, password=parsed_args.password
                    )

        print_success(
            f"Updated user account '{updated_account.username}' "
            f"({updated_account.user_account_id})"
        )

        return ContinueSignal()

    @classmethod
    async def _handle_delete_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await context.client_session.rest_api.delete_user_account(
            user_account_id=parsed_args.user_account_id,
        )
        cls._invalidate_user_accounts_completion(context)
        print_success(f"Deleted user account '{parsed_args.user_account_id}'")

        return ContinueSignal()

    @staticmethod
    async def _handle_logout_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await context.client_session.rest_api.logout_user_account(
            user_account_id=parsed_args.user_account_id,
        )
        print_success(
            f"Logged out all active sessions for user account "
            f"'{parsed_args.user_account_id}'"
        )

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        if (
            parsed_args.sub_command not in ("list", "create")
            and parsed_args.user_account_id is not None
        ):
            user_account_id = await resolve_id(
                typed_id=parsed_args.user_account_id,
                list_method=context.client_session.rest_api.get_all_user_accounts,
                id_field="user_account_id",
                kind="user account",
            )
            if user_account_id is None:
                return ContinueSignal()
            parsed_args.user_account_id = user_account_id

        match parsed_args.sub_command:
            case "list":
                return await self._handle_list_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "info":
                return await self._handle_info_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "create":
                return await self._handle_create_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "update":
                return await self._handle_update_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "delete":
                return await self._handle_delete_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case "logout":
                return await self._handle_logout_sub_command(
                    parsed_args=parsed_args,
                    context=context,
                )
            case _:
                raise AssertionError(
                    f"Unknown user_account sub-command '{parsed_args.sub_command}'"
                )
