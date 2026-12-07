import argparse
import asyncio
import sys
from collections.abc import Awaitable, Callable
from typing import Any

from rich.table import Table
from rich.text import Text

from consortium.cli.commands.common import (
    CLIArgumentParser,
    add_dry_run_option,
    add_interactive_option,
    add_json_option,
    add_verbose_option_to_direct_commands,
    add_yes_option,
    json_value,
)
from consortium.cli.context import CLIContext
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_ERROR,
    EXIT_OK,
    CLIError,
    CLIUsageError,
    emit_json,
    print_error,
    print_note,
    print_warning,
    stdout_console,
)

PASSWORD_HAZARD = (
    "--password can expose the secret through shell history and process listings; "
    "prefer --password-stdin or the interactive prompt."
)
SERVER_CONFIG_HELP = (
    "Server configuration file naming the database to use. Defaults to "
    "data/server/server_config.json."
)


class _Cancelled(Exception):
    pass


def _add_server_config_option(
    parser: argparse.ArgumentParser, group_level: bool = False
) -> None:
    # Subcommand copies suppress their default so they never overwrite a value given
    # before the subcommand name (`account -s PATH list`).
    parser.add_argument(
        "-s",
        "--server-config",
        default=None if group_level else argparse.SUPPRESS,
        metavar="PATH",
        help=SERVER_CONFIG_HELP,
    )


def _add_password_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--password", default=None, help=PASSWORD_HAZARD)
    group.add_argument(
        "--password-stdin",
        action="store_true",
        help="Read the password from the first line of standard input",
    )


def _register_list_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="list", help="List user accounts")
    parser.add_argument("--role", default=None, help="Only list accounts with a role")
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_show_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="show", help="Show one user account")
    parser.add_argument("account", help="Username, UUID or unambiguous UUID prefix")
    parser.add_argument(
        "--permissions", action="store_true", help="Include the role's permissions"
    )
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_create_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="create", help="Create a user account")
    parser.add_argument("username", nargs="?")
    parser.add_argument(
        "--role", default=None, help="Role for the account (default: SPECTATOR)"
    )
    _add_password_options(parser=parser)
    add_interactive_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_update_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(
        name="update", help="Change an account's username, role or password"
    )
    parser.add_argument("account", help="Username, UUID or unambiguous UUID prefix")
    parser.add_argument("--username", default=None, help="New username")
    parser.add_argument("--role", default=None, help="New role")
    _add_password_options(parser=parser)
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_passwd_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="passwd", help="Change an account's password")
    parser.add_argument("account", help="Username, UUID or unambiguous UUID prefix")
    _add_password_options(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_delete_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="delete", help="Delete user accounts")
    parser.add_argument(
        "accounts", nargs="+", metavar="account", help="Username, UUID or UUID prefix"
    )
    add_yes_option(parser=parser)
    add_dry_run_option(parser=parser)
    _add_server_config_option(parser=parser)
    add_json_option(parser=parser)


def _register_browse_parser(commands: argparse._SubParsersAction) -> None:
    parser = commands.add_parser(name="browse", help="Browse accounts interactively")
    _add_server_config_option(parser=parser)


def register_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        name="account",
        help="Manage server user accounts stored in the database",
        description=(
            "Manage server user accounts stored in the configured database. Changes "
            "are saved immediately; sessions on an already-running server are not "
            "revoked. " + PASSWORD_HAZARD
        ),
    )
    parser.set_defaults(handler=handle, account_parser=parser)
    _add_server_config_option(parser=parser, group_level=True)
    commands = parser.add_subparsers(
        dest="account_command", parser_class=CLIArgumentParser
    )
    _register_list_parser(commands=commands)
    _register_browse_parser(commands=commands)
    _register_show_parser(commands=commands)
    _register_create_parser(commands=commands)
    _register_update_parser(commands=commands)
    _register_passwd_parser(commands=commands)
    _register_delete_parser(commands=commands)
    add_verbose_option_to_direct_commands(commands=commands)


def _make_context(arguments: argparse.Namespace) -> CLIContext:
    # The browser shares this factory but never has --verbose (see
    # add_verbose_option_to_direct_commands).
    return CLIContext(
        server_config_path=arguments.server_config,
        verbose=getattr(arguments, "verbose", False),
    )


def handle(arguments: argparse.Namespace) -> int:
    if arguments.account_command in (None, "browse"):
        from consortium.cli.ui import account_browser

        return account_browser.run_account_browser(
            context_factory=lambda: _make_context(arguments=arguments),
            server_config=arguments.server_config,
        )
    try:
        result = _run(arguments=arguments)
        failures = getattr(result, "failures", [])
        if arguments.json:
            emit_json(
                ok=not failures,
                result=json_value(value=result),
                errors=[json_value(value=item) for item in failures],
            )
        else:
            render_result(arguments=arguments, result=result)
        return EXIT_ERROR if failures else EXIT_OK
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


def _read_password(arguments: argparse.Namespace, required: bool) -> str | None:
    if arguments.password is not None:
        return arguments.password
    if arguments.password_stdin:
        line = sys.stdin.readline()
        return line[:-2] if line.endswith("\r\n") else line.rstrip("\n")
    if not required:
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise CLIUsageError(
            "A password is required; pass --password-stdin (recommended) or --password."
        )
    from consortium.cli.ui import widgets

    password = widgets.prompt_password(message="Password", confirm_password=True)
    if password is None:
        raise _Cancelled
    return password


def _run(arguments: argparse.Namespace) -> Any:
    command = arguments.account_command
    password = None
    username = getattr(arguments, "username", None)
    role = getattr(arguments, "role", None)
    if command == "create":
        if arguments.interactive:
            username, role, password = _create_interactive(arguments=arguments)
        elif username is None:
            raise CLIUsageError("A username is required (or pass --interactive).")
        if password is None:
            password = _read_password(
                arguments=arguments, required=not arguments.dry_run
            )
    elif command == "passwd":
        password = _read_password(arguments=arguments, required=True)
    elif command == "update":
        password = _read_password(arguments=arguments, required=False)

    async def execute(context: CLIContext) -> Any:
        from consortium.cli.operations import accounts

        if command == "list":
            return await accounts.list_accounts(context=context, role=arguments.role)
        if command == "show":
            return await accounts.show_account(
                context=context,
                selector=arguments.account,
                include_permissions=arguments.permissions,
            )
        if command == "create":
            return await accounts.create_account(
                context=context,
                username=username,
                password=password,
                role=role or accounts.DEFAULT_ROLE,
                dry_run=arguments.dry_run,
            )
        raise CLIUsageError(f"Unknown account command '{command}'.")

    if command in ("update", "passwd"):
        return _update(arguments=arguments, password=password)
    if command == "delete":
        return _delete(arguments=arguments)
    return _run_async(arguments=arguments, execute=execute)


def _run_async(
    arguments: argparse.Namespace,
    execute: Callable[[CLIContext], Awaitable[Any]],
) -> Any:
    async def main() -> Any:
        # The context disposes the database on this same event loop.
        async with _make_context(arguments=arguments) as context:
            return await execute(context)

    from consortium.server.exceptions.service_exceptions.base_service_exception import (
        BaseServiceError,
    )

    try:
        return asyncio.run(main())
    except BaseServiceError as error:
        raise CLIError(error.message or str(error)) from error


def _confirm(message: str) -> bool:
    from consortium.cli.ui import widgets

    return widgets.confirm(message=message, default=False, danger=True) is True


def _require_confirmation_allowed(arguments: argparse.Namespace) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise CLIUsageError(
            "Confirmation is required; pass --yes (or --dry-run to preview)."
        )


def _update(arguments: argparse.Namespace, password: str | None) -> Any:
    from consortium.cli.operations import accounts

    options = {
        "selector": arguments.account,
        "username": getattr(arguments, "username", None),
        "role": getattr(arguments, "role", None),
        "password": password,
    }
    dry_run = getattr(arguments, "dry_run", False)
    preview = _run_async(
        arguments=arguments,
        execute=lambda context: accounts.update_account(
            context=context, dry_run=True, **options
        ),
    )
    if dry_run:
        return preview
    confirmed = False
    if preview.demotes_last_admin:
        print_warning(
            message=f"'{preview.account.username}' is the last ADMIN account; this "
            "change leaves no administrator."
        )
        if not getattr(arguments, "yes", False):
            _require_confirmation_allowed(arguments=arguments)
            if not _confirm(message="Change the role anyway?"):
                raise _Cancelled
        confirmed = True
    result = _run_async(
        arguments=arguments,
        execute=lambda context: accounts.update_account(
            context=context, confirmed_last_admin=confirmed, **options
        ),
    )
    if "role" in result.changed_fields:
        print_note(message=accounts.LIVE_SESSION_NOTE)
    return result


def _delete(arguments: argparse.Namespace) -> Any:
    from consortium.cli.operations import accounts
    from consortium.cli.operations.components import ItemSuccess

    plan = _run_async(
        arguments=arguments,
        execute=lambda context: accounts.plan_delete_accounts(
            context=context, selectors=arguments.accounts
        ),
    )
    if not plan.targets:
        message = (
            "; ".join(item.error for item in plan.failures)
            if plan.failures
            else "Specify at least one account to delete."
        )
        raise CLIUsageError(message)
    if arguments.dry_run:
        if plan.removes_last_admin:
            print_warning(message="This would delete the last ADMIN account.")
        return accounts.AccountDeleteResult(
            successes=[
                ItemSuccess(identifier=target.username, changed=False)
                for target in plan.targets
            ],
            failures=plan.failures,
            removes_last_admin=plan.removes_last_admin,
        )
    if plan.removes_last_admin:
        print_warning(message="This deletes the last ADMIN account.")
    if not arguments.yes:
        _require_confirmation_allowed(arguments=arguments)
        names = ", ".join(target.username for target in plan.targets)
        if not _confirm(message=f"Delete {names}?"):
            raise _Cancelled
    result = _run_async(
        arguments=arguments,
        execute=lambda context: accounts.delete_accounts(
            context=context,
            selectors=[target.user_account_id for target in plan.targets],
            confirmed_last_admin=True,
        ),
    )
    if result.successes:
        print_note(message=accounts.LIVE_SESSION_NOTE)
    return accounts.AccountDeleteResult(
        successes=result.successes,
        failures=[*plan.failures, *result.failures],
        removes_last_admin=plan.removes_last_admin,
    )


def _create_interactive(
    arguments: argparse.Namespace,
) -> tuple[str, str, str]:
    from consortium.cli.ui import widgets

    widgets.require_interactive_tty(
        direct_command_hint="Use `consortium account create <username>` instead."
    )
    username = arguments.username or widgets.prompt_text(
        message="Username",
        validator=lambda value: None if value.strip() else "Username cannot be empty.",
    )
    if username is None:
        raise _Cancelled
    with _make_context(arguments=arguments) as context:
        roles = sorted(
            context.get_server_services().authorization_service.get_all_roles()
        )
    role = arguments.role
    if role is None:
        role = widgets.select_one(
            message="Role",
            options=[(name, name) for name in roles],
        )
        if role is None:
            raise _Cancelled
    password = _read_password(arguments=arguments, required=True)
    return username, role, password if password is not None else ""


def _account_table(entries: list[Any]) -> Table:
    table = Table(show_edge=False)
    table.add_column("Username")
    table.add_column("Role")
    table.add_column("ID")
    for entry in entries:
        table.add_row(entry.username, entry.role, entry.user_account_id or "-")
    return table


def render_result(arguments: argparse.Namespace, result: Any) -> None:
    command = arguments.account_command
    if command == "list":
        if result:
            stdout_console.print(_account_table(entries=result))
        else:
            print("No user accounts.")
    elif command == "show":
        account = result.account
        print(f"Username: {account.username}")
        print(f"Role: {account.role}")
        print(f"ID: {account.user_account_id}")
        if result.permissions is not None:
            print("Permissions: " + (", ".join(result.permissions) or "none"))
    elif command == "create":
        prefix = "Dry run: would create" if arguments.dry_run else "Created"
        stdout_console.print(
            Text(f"{prefix} account {result.username} with role {result.role}.")
        )
    elif command in ("update", "passwd"):
        dry = getattr(arguments, "dry_run", False)
        verb = "Dry run: would update" if dry else "Updated"
        fields = ", ".join(result.changed_fields) or "nothing (already up to date)"
        print(f"{verb} {result.account.username}: {fields}.")
    else:
        for item in result.successes:
            print(
                ("Dry run: would delete " if arguments.dry_run else "Deleted ")
                + item.identifier
            )
        for item in result.failures:
            print_error(message=f"{item.identifier}: {item.error}")
        print(
            f"{len(result.successes)} {'planned' if arguments.dry_run else 'deleted'}, "
            f"{len(result.failures)} failed."
        )
