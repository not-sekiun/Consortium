import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from rich.text import Text

from consortium.cli.commands.common import (
    CLIArgumentParser,
    add_dry_run_option,
    add_json_option,
    add_verbose_option_to_direct_commands,
    add_yes_option,
    json_value,
)
from consortium.cli.context import CLIContext
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_OK,
    EXIT_USAGE,
    CLIError,
    CLIUsageError,
    emit_json,
    print_error,
    print_fields,
    print_line,
    print_listing,
    print_note,
)

SERVER_CONFIG_HELP = (
    "Server configuration file naming the database to use. Defaults to "
    "data/server/server_config.yaml."
)
PERMISSION_HELP = (
    "A permission the role grants, ALL, or a group: a domain (listeners), an action "
    "(read) or both (listeners:read); repeat for more"
)
LIVE_SERVER_NOTE = (
    "Role changes are saved to the database immediately, but a running server keeps "
    "the role permissions it loaded at startup until it restarts. Use the REST API to "
    "change roles on a running server."
)


class _Cancelled(Exception):
    pass


def _add_server_config_option(
    parser: argparse.ArgumentParser, group_level: bool = False
) -> None:
    # Subcommand copies suppress their default so they never overwrite a value given
    # before the subcommand name (`role -s PATH list`).
    parser.add_argument(
        "-s",
        "--server-config",
        default=None if group_level else argparse.SUPPRESS,
        metavar="PATH",
        help=SERVER_CONFIG_HELP,
    )


def _register_list_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="list", help="List roles")
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_show_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="show", help="Show a role and its permissions")
    parser.add_argument("role", help="Role name or ID")
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_create_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="create", help="Create a role")
    parser.add_argument("name")
    parser.add_argument("--description", default="", help="What the role is for")
    parser.add_argument(
        "--permission",
        dest="permissions",
        action="append",
        default=[],
        metavar="PERMISSION",
        help=PERMISSION_HELP,
    )
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_update_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="update", help="Change a role's name, description or permissions"
    )
    parser.add_argument("role", help="Role name or ID")
    parser.add_argument("--name", default=None, help="New name")
    parser.add_argument("--description", default=None, help="New description")
    permissions = parser.add_mutually_exclusive_group()
    permissions.add_argument(
        "--permission",
        dest="permissions",
        action="append",
        default=None,
        metavar="PERMISSION",
        help=PERMISSION_HELP + "; replaces all of the role's permissions",
    )
    permissions.add_argument(
        "--clear-permissions",
        action="store_true",
        help="Remove every permission from the role",
    )
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_delete_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="delete", help="Delete a role that no user account holds"
    )
    parser.add_argument("role", help="Role name or ID")
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        name="role",
        help="Manage server roles stored in the database",
        description="Manage server roles stored in the configured database. "
        + LIVE_SERVER_NOTE,
    )
    parser.set_defaults(handler=handle, role_parser=parser)
    _add_server_config_option(parser=parser, group_level=True)
    commands = parser.add_subparsers(
        dest="role_command", parser_class=CLIArgumentParser
    )
    _register_list_parser(commands=commands)
    _register_show_parser(commands=commands)
    _register_create_parser(commands=commands)
    _register_update_parser(commands=commands)
    _register_delete_parser(commands=commands)
    add_verbose_option_to_direct_commands(commands=commands)


def _make_context(arguments: argparse.Namespace) -> CLIContext:
    return CLIContext(
        server_config_path=arguments.server_config,
        verbose=arguments.verbose,
    )


def handle(arguments: argparse.Namespace) -> int:
    if arguments.role_command is None:
        arguments.role_parser.print_help()
        return EXIT_USAGE
    try:
        result = _run(arguments=arguments)
        if arguments.json:
            emit_json(ok=True, result=json_value(value=result))
        else:
            render_result(arguments=arguments, result=result)
        return EXIT_OK
    except KeyboardInterrupt, _Cancelled:
        if arguments.json:
            emit_json(ok=False, errors=[{"message": "Cancelled."}])
        return EXIT_CANCELLED
    except CLIError as error:
        if arguments.json:
            emit_json(ok=False, errors=[{"message": str(error)}])
        else:
            print_error(message=str(error))
        return error.exit_code


def _run(arguments: argparse.Namespace) -> Any:
    from consortium.cli.operations import roles

    command = arguments.role_command
    if command == "delete" and not (arguments.yes or arguments.dry_run):
        # The role is checked before asking, so a delete that would fail never asks.
        target = _run_async(
            arguments=arguments,
            execute=lambda context: roles.plan_delete_role(
                context=context, selector=arguments.role
            ),
        )
        _confirm_delete(role=target.name)

    async def execute(context: CLIContext) -> Any:
        if command == "list":
            return await roles.list_role_entries(context=context)
        if command == "show":
            return await roles.show_role(context=context, selector=arguments.role)
        if command == "create":
            return await roles.create_role(
                context=context,
                name=arguments.name,
                description=arguments.description,
                permissions=arguments.permissions,
                dry_run=arguments.dry_run,
            )
        if command == "update":
            return await roles.update_role(
                context=context,
                selector=arguments.role,
                name=arguments.name,
                description=arguments.description,
                permissions=[]
                if arguments.clear_permissions
                else arguments.permissions,
                dry_run=arguments.dry_run,
            )
        if command == "delete":
            return await roles.delete_role(
                context=context, selector=arguments.role, dry_run=arguments.dry_run
            )
        raise CLIUsageError(f"Unknown role command '{command}'.")

    result = _run_async(arguments=arguments, execute=execute)
    changed = command in ("create", "delete") or (
        command == "update" and result.changed_fields
    )
    if changed and not getattr(arguments, "dry_run", False):
        print_note(message=LIVE_SERVER_NOTE)
    return result


def _run_async(
    arguments: argparse.Namespace,
    execute: Callable[[CLIContext], Awaitable[Any]],
) -> Any:
    async def main() -> Any:
        # The context disposes the database on this same event loop.
        async with _make_context(arguments=arguments) as context:
            return await execute(context)

    from consortium.framework.service_exceptions.base_service_exception import (
        BaseServiceError,
    )

    try:
        return asyncio.run(main())
    except BaseServiceError as error:
        raise CLIError(error.message or str(error)) from error


def _confirm_delete(role: str) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise CLIUsageError(
            "Confirmation is required; pass --yes (or --dry-run to preview)."
        )
    from consortium.cli.ui import widgets

    if (
        widgets.confirm(message=f"Delete role {role}?", default=False, danger=True)
        is not True
    ):
        raise _Cancelled


def render_result(arguments: argparse.Namespace, result: Any) -> None:
    command = arguments.role_command
    dry_run = getattr(arguments, "dry_run", False)
    if command == "list":
        print_listing(
            "Roles",
            ("Name", "Permissions", "Description", "ID"),
            [
                (
                    Text(role.name),
                    Text(
                        "all"
                        if "ALL" in role.permissions
                        else str(len(role.permissions))
                    ),
                    Text(role.description),
                    Text(role.role_id or "-", style="dim"),
                )
                for role in result
            ],
            numeric=("Permissions",),
            min_width=80,
            id_column="ID",
        )
    elif command == "show":
        print_fields(
            {
                "Name": result.name,
                "ID": str(result.role_id),
                "Description": result.description or "-",
                "Permissions": ", ".join(result.permissions) or "none",
            }
        )
    elif command == "create":
        prefix = "Dry run: would create" if dry_run else "Created"
        print_line(
            f"{prefix} role {result.name} with permissions: "
            f"{', '.join(result.permissions) or 'none'}."
        )
    elif command == "update":
        verb = "Dry run: would update" if dry_run else "Updated"
        fields = ", ".join(result.changed_fields) or "nothing (already up to date)"
        print_line(f"{verb} role {result.role.name}: {fields}.")
        if "permissions" in result.changed_fields:
            print_line(f"Permissions: {', '.join(result.role.permissions) or 'none'}.")
    else:
        prefix = "Dry run: would delete" if dry_run else "Deleted"
        print_line(f"{prefix} role {result.name}.")
