from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from rich.table import Table
from rich.text import Text

from consortium.api.models.user_models import UserSort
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
    format_datetime_as_human_readable_str,
    format_role_str_with_color,
)
from consortium.client.ui.messages import print_success
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.resource_ids import resolve_id


class UserCommand(BaseConnectedCommand):
    name = "user"
    description = "Manage logged-in users through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          user list
          user info
          user info 123e4567-e89b-12d3-a456-426614174000
          user rename "New Display Name"
          user rename 123e4567-e89b-12d3-a456-426614174000 "New Display Name"
          user logout 123e4567-e89b-12d3-a456-426614174000

        Notes:
          Every sub-command carries its own help, for example:
            user rename --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": Autocomplete.USER_ID,
        "rename": Autocomplete.USER_ID,
        "logout": Autocomplete.USER_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List all currently logged-in users along with their essential information.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user list
                """,
            ),
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(
            parser=parser_list, searched_fields="username or display name"
        )
        add_sort_arguments(parser=parser_list, sort_type=UserSort)
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help=(
                "Display information for the current user, or for a specific "
                "logged-in user by their ID."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user info  # Displays information for the current user if the user ID is not specified.
                  user info 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_info.add_argument(
            "user_id",
            help=(
                "ID of the user to display information for (defaults to the current "
                "user if not provided)."
            ),
            nargs="?",
            default=None,
        )

        parser_rename = subparsers.add_parser(
            "rename",
            help=(
                "Set the display name of the current user, or of a specific logged-in "
                "user by their ID."
            ),
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user rename "New Display Name"  # Renames the current user if the user ID is not specified.
                  user rename 123e4567-e89b-12d3-a456-426614174000 "New Display Name"
                """,
            ),
        )
        parser_rename.add_argument(
            "user_id",
            help=(
                "ID of the user to rename (defaults to the current user if not "
                "provided)."
            ),
            nargs="?",
            default=None,
        )
        parser_rename.add_argument(
            "display_name",
            help="New display name for the user.",
        )

        parser_logout = subparsers.add_parser(
            "logout",
            help="Force log out a logged-in user by their ID.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  user logout 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_logout.add_argument(
            "user_id",
            help="ID of the user to log out.",
        )

    @staticmethod
    async def _handle_list_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        users = await context.client_session.rest_api.get_all_users(
            search=parsed_args.search,
            sort=get_sort_value(parsed_args=parsed_args, sort_type=UserSort),
            limit=parsed_args.limit,
        )

        table = Table(title="Users", highlight=True)
        add_id_column(table=table)
        table.add_column("Username")
        table.add_column("Display Name")
        table.add_column("Role")
        table.add_column("Datetime Connected")
        table.add_column("Last Active")
        for user in users:
            add_table_row(
                table,
                create_id_cell(resource_id=user.user_id, full_id=parsed_args.full_id),
                user.username,
                user.display_name,
                Text.from_markup(
                    format_role_str_with_color(role=user.role.name),
                    emoji=False,
                ),
                format_datetime_as_human_readable_str(
                    datetime_str=user.datetime_connected,
                    include_elapsed_time=True,
                ),
                format_datetime_as_human_readable_str(
                    datetime_str=user.datetime_last_active,
                    include_elapsed_time=True,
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
        if parsed_args.user_id is None:
            user = await rest_api.get_own_user()
        else:
            user = await rest_api.get_user(user_id=parsed_args.user_id)

        user_account = user.user_account
        table = Table(title="User Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "User ID", user.user_id)
        add_table_row(table, "Username", user.username)
        add_table_row(table, "Display Name", user.display_name)
        add_table_row(
            table,
            "Role",
            Text.from_markup(
                format_role_str_with_color(role=user.role.name),
                emoji=False,
            ),
        )
        add_table_row(
            table,
            "User Account",
            f"{user_account.username} ({user_account.user_account_id})"
            if user_account is not None
            else "None",
        )
        add_table_row(
            table,
            "Datetime Connected",
            format_datetime_as_human_readable_str(
                datetime_str=user.datetime_connected,
                include_elapsed_time=True,
            ),
        )
        add_table_row(
            table,
            "Datetime Last Active",
            format_datetime_as_human_readable_str(
                datetime_str=user.datetime_last_active,
                include_elapsed_time=True,
            ),
        )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_rename_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        if parsed_args.user_id is None:
            updated_user = await rest_api.update_own_user(
                display_name=parsed_args.display_name,
            )
            print_success(
                f"Updated display name of current user '{updated_user.username}' "
                f"({updated_user.user_id}) to '{updated_user.display_name}'"
            )
        else:
            updated_user = await rest_api.update_user(
                user_id=parsed_args.user_id,
                display_name=parsed_args.display_name,
            )
            print_success(
                f"Updated display name of user '{updated_user.username}' "
                f"({updated_user.user_id}) to '{updated_user.display_name}'"
            )

        return ContinueSignal()

    @staticmethod
    async def _handle_logout_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        await context.client_session.rest_api.logout_user(
            user_id=parsed_args.user_id,
        )
        print_success(f"Logged out user '{parsed_args.user_id}'")

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

        if parsed_args.sub_command != "list" and parsed_args.user_id is not None:
            user_id = await resolve_id(
                typed_id=parsed_args.user_id,
                list_method=context.client_session.rest_api.get_all_users,
                id_field="user_id",
                kind="user",
            )
            if user_id is None:
                return ContinueSignal()
            parsed_args.user_id = user_id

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
            case "rename":
                return await self._handle_rename_sub_command(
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
                    f"Unknown user sub-command '{parsed_args.sub_command}'"
                )
