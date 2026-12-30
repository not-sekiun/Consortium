from argparse import ArgumentParser, Namespace, RawDescriptionHelpFormatter

from rich.table import Table
from rich.text import Text

from consortium.api.models.enums import UserPermissions
from consortium.api.models.role_models import RoleSort
from consortium.api.permission_groups import expand_permissions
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
from consortium.client.ui.messages import print_error, print_success
from consortium.client.ui.tables import add_id_column, add_table_row, create_id_cell
from consortium.client.utils.commands.arguments import (
    add_full_id_argument,
    add_limit_argument,
    add_search_argument,
    add_sort_arguments,
    get_sort_value,
)
from consortium.client.utils.commands.resource_ids import is_id_or_prefix, resolve_id

_PERMISSION_HELP = (
    "A permission the role grants, ALL, or a group: a domain (listeners), an action "
    "(read) or both (listeners:read); repeat for more."
)


class RoleCommand(BaseConnectedCommand):
    name = "role"
    description = "Manage roles and their permissions through its sub-commands"
    epilog = format_argparse_epilog(
        """
        Examples:
          role list
          role info OPERATOR
          role create AUDITOR -d "Reads agents" -p READ_ALL_AGENTS -p READ_ALL_LISTENERS
          role update AUDITOR -n AUDIT -p READ_ALL_AGENTS
          role delete AUDIT

        Notes:
          Roles are given by name or ID. Every sub-command carries its own help, for
          example:
            role update --help
        """,
    )
    autocompletes = {
        "list": None,
        "info": Autocomplete.ROLE_ID,
        "create": None,
        "update": Autocomplete.ROLE_ID,
        "delete": Autocomplete.ROLE_ID,
    }

    def configure_parser(self, parser: ArgumentParser) -> None:
        subparsers = parser.add_subparsers(
            help="Available sub-commands", dest="sub_command", required=True
        )

        parser_list = subparsers.add_parser(
            "list",
            help="List all roles along with their essential information.",
        )
        add_full_id_argument(parser=parser_list)
        add_search_argument(parser=parser_list, searched_fields="name or description")
        add_sort_arguments(parser=parser_list, sort_type=RoleSort)
        add_limit_argument(parser=parser_list)

        parser_info = subparsers.add_parser(
            "info",
            help="Display a role and the permissions it grants.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  role info OPERATOR
                  role info 123e4567-e89b-12d3-a456-426614174000
                """,
            ),
        )
        parser_info.add_argument("role", help="Name or ID of the role.")

        parser_create = subparsers.add_parser(
            "create",
            help="Create a new role.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  role create AUDITOR -p READ_ALL_AGENTS -p READ_ALL_LISTENERS
                  role create LISTENER_ADMIN -p listeners -p agents:read
                  role create ROOT -p ALL
                  role create EMPTY -d "Grants nothing yet"

                Notes:
                  A group is saved as the permissions it stands for now. ALL is saved as
                  it is, and also grants the permissions that later releases add.
                """,
            ),
        )
        parser_create.add_argument("name", help="Name of the new role.")
        parser_create.add_argument(
            "-d",
            "--description",
            help="What the role is for.",
            default="",
        )
        parser_create.add_argument(
            "-p",
            "--permission",
            dest="permissions",
            help=_PERMISSION_HELP,
            action="append",
            default=[],
        )

        parser_update = subparsers.add_parser(
            "update",
            help="Update a role's name, description or permissions.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  role update AUDITOR -n AUDIT
                  role update AUDITOR -p READ_ALL_AGENTS -p READ_ALL_LISTENERS
                  role update AUDITOR --clear-permissions

                Notes:
                  --permission replaces all of the role's permissions and
                  --clear-permissions removes them all. Permission changes apply to
                  every session holding the role from its next request.
                """,
            ),
        )
        parser_update.add_argument("role", help="Name or ID of the role to update.")
        parser_update.add_argument(
            "-n", "--name", help="New name for the role.", default=None
        )
        parser_update.add_argument(
            "-d", "--description", help="New description for the role.", default=None
        )
        permissions = parser_update.add_mutually_exclusive_group()
        permissions.add_argument(
            "-p",
            "--permission",
            dest="permissions",
            help=_PERMISSION_HELP,
            action="append",
            default=None,
        )
        permissions.add_argument(
            "--clear-permissions",
            help="Remove every permission from the role.",
            action="store_true",
        )

        parser_delete = subparsers.add_parser(
            "delete",
            help="Delete a role that no user account holds.",
            formatter_class=RawDescriptionHelpFormatter,
            epilog=format_argparse_epilog(
                """
                Examples:
                  role delete AUDITOR
                """,
            ),
        )
        parser_delete.add_argument("role", help="Name or ID of the role to delete.")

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

    @staticmethod
    def _colored_role_name(name: str) -> Text:
        return Text.from_markup(format_role_str_with_color(role=name), emoji=False)

    @classmethod
    async def _handle_list_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        roles = await context.client_session.rest_api.get_all_roles(
            search=parsed_args.search,
            sort=get_sort_value(parsed_args=parsed_args, sort_type=RoleSort),
            limit=parsed_args.limit,
        )
        # No event says that a role was created or deleted, so the role IDs to complete
        # are fetched again after each listing and each change made here.
        context.client_session.completion_store.invalidate(Autocomplete.ROLE_ID)

        table = Table(title="Roles", highlight=True)
        add_id_column(table=table)
        table.add_column("Name")
        table.add_column("Permissions")
        table.add_column("Description")
        for role in roles:
            add_table_row(
                table,
                create_id_cell(resource_id=role.role_id, full_id=parsed_args.full_id),
                cls._colored_role_name(name=role.name),
                "all"
                if UserPermissions.ALL in role.permissions
                else str(len(role.permissions)),
                role.description,
            )
        console.print(table, "")

        return ContinueSignal()

    @classmethod
    async def _handle_info_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        role_id = await cls._resolve_role_id(rest_api=rest_api, role=parsed_args.role)
        if role_id is None:
            return ContinueSignal()
        role = await rest_api.get_role(role_id=role_id)

        table = Table(title="Role Information", highlight=True)
        table.add_column("Information")
        table.add_column("Data")
        add_table_row(table, "Role ID", role.role_id)
        add_table_row(table, "Name", cls._colored_role_name(name=role.name))
        add_table_row(table, "Description", role.description or "-")
        add_table_row(
            table,
            "Permissions",
            "\n".join(str(permission) for permission in role.permissions) or "none",
        )
        console.print(table, "")

        return ContinueSignal()

    @staticmethod
    async def _handle_create_sub_command(
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        try:
            permissions = [
                str(permission)
                for permission in expand_permissions(names=parsed_args.permissions)
            ]
        except ValueError as exc:
            print_error(str(exc))
            return ContinueSignal()
        role = await context.client_session.rest_api.create_role(
            name=parsed_args.name,
            description=parsed_args.description,
            permissions=permissions,
        )
        context.client_session.completion_store.invalidate(Autocomplete.ROLE_ID)
        print_success(
            f"Created role '{role.name}' ({role.role_id}) with permissions: "
            f"{', '.join(role.permissions) or 'none'}"
        )

        return ContinueSignal()

    @classmethod
    async def _handle_update_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        permissions = [] if parsed_args.clear_permissions else parsed_args.permissions
        if (
            parsed_args.name is None
            and parsed_args.description is None
            and permissions is None
        ):
            print_error(
                "At least one field to update must be specified "
                "(--name, --description, --permission, or --clear-permissions)."
            )
            return ContinueSignal()
        if permissions is not None:
            try:
                permissions = [
                    str(permission)
                    for permission in expand_permissions(names=permissions)
                ]
            except ValueError as exc:
                print_error(str(exc))
                return ContinueSignal()
        rest_api = context.client_session.rest_api
        role_id = await cls._resolve_role_id(rest_api=rest_api, role=parsed_args.role)
        if role_id is None:
            return ContinueSignal()
        role = await rest_api.update_role(
            role_id=role_id,
            name=parsed_args.name,
            description=parsed_args.description,
            permissions=permissions,
        )
        message = f"Updated role '{role.name}' ({role.role_id})"
        if permissions is not None:
            message += f" with permissions: {', '.join(role.permissions) or 'none'}"
        print_success(message)

        return ContinueSignal()

    @classmethod
    async def _handle_delete_sub_command(
        cls,
        parsed_args: Namespace,
        context: ConnectedContext,
    ) -> InterpreterSignal:
        rest_api = context.client_session.rest_api
        role_id = await cls._resolve_role_id(rest_api=rest_api, role=parsed_args.role)
        if role_id is None:
            return ContinueSignal()
        await rest_api.delete_role(role_id=role_id)
        context.client_session.completion_store.invalidate(Autocomplete.ROLE_ID)
        print_success(f"Deleted role '{parsed_args.role}' ({role_id})")

        return ContinueSignal()

    async def run(self, context: ConnectedContext) -> InterpreterSignal:
        parsed_args = context.parsed_args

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
            case _:
                raise AssertionError(
                    f"Unknown role sub-command '{parsed_args.sub_command}'"
                )
