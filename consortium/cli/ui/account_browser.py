import asyncio
import shlex
from collections.abc import Awaitable, Callable

from rich.panel import Panel

from consortium.cli.context import CLIContext
from consortium.cli.operations import accounts
from consortium.cli.output import (
    EXIT_CANCELLED,
    EXIT_OK,
    CLIError,
    print_error,
    print_note,
    stdout_console,
)
from consortium.cli.ui import widgets
from consortium.cli.ui.widgets import BrowserItem, BrowserState

type ContextFactory = Callable[[], CLIContext]


def _run[T](
    context_factory: ContextFactory, operation: Callable[[CLIContext], Awaitable[T]]
) -> T:
    """Runs one operation on a fresh context, closing the database before returning.

    No database connection or session survives into the next interactive prompt.
    """

    async def main() -> T:
        async with context_factory() as context:
            return await operation(context)

    return asyncio.run(main())


def _tip(arguments: list[str], server_config: str | None) -> None:
    config_args = ["-s", server_config] if server_config is not None else []
    print("Tip: " + shlex.join(["consortium", "account", *arguments, *config_args]))


def _items(entries: list[accounts.AccountEntry]) -> list[BrowserItem]:
    return [
        BrowserItem(
            id=entry.user_account_id or entry.username,
            label=f"{entry.username}  [{entry.role}]",
            category=entry.role,
        )
        for entry in entries
    ]


def _details(
    context_factory: ContextFactory,
    account_id: str,
    server_config: str | None,
) -> None:
    details = _run(
        context_factory,
        lambda context: accounts.show_account(
            context=context, selector=account_id, include_permissions=True
        ),
    )
    account = details.account
    body = "\n".join(
        [
            f"Username: {account.username}",
            f"Role: {account.role}",
            f"ID: {account.user_account_id}",
            "Permissions: " + (", ".join(details.permissions or []) or "none"),
        ]
    )
    stdout_console.print(Panel(body, title="Account"))
    _tip(
        arguments=["show", account.username, "--permissions"],
        server_config=server_config,
    )
    choice = widgets.select_one(
        message=account.username,
        options=[
            ("username", "Change username"),
            ("role", "Change role"),
            ("password", "Change password"),
            ("delete", "Delete"),
            ("back", "Back"),
        ],
    )
    if choice in ("username", "role", "password"):
        _update(
            context_factory=context_factory,
            account_id=account_id,
            field=choice,
            server_config=server_config,
        )
    elif choice == "delete":
        _delete(
            context_factory=context_factory,
            ids=[account_id],
            server_config=server_config,
        )


def _prompt_new_password(message: str = "New password") -> str | None:
    return widgets.prompt_password(message=message, confirm_password=True)


def _choose_role(context_factory: ContextFactory) -> str | None:
    with context_factory() as context:
        roles = sorted(
            context.get_server_services().authorization_service.get_all_roles()
        )
    return widgets.select_one(message="Role", options=[(name, name) for name in roles])


def _create(context_factory: ContextFactory, server_config: str | None) -> None:
    username = widgets.prompt_text(
        message="Username",
        validator=lambda value: None if value.strip() else "Username cannot be empty.",
    )
    if username is None:
        return
    role = _choose_role(context_factory=context_factory)
    password = _prompt_new_password(message="Password") if role is not None else None
    if role is None or password is None:
        return
    entry = _run(
        context_factory,
        lambda context: accounts.create_account(
            context=context, username=username, password=password, role=role
        ),
    )
    print(f"Created account {entry.username} with role {entry.role}.")
    _tip(
        arguments=["create", entry.username, "--role", entry.role, "--password-stdin"],
        server_config=server_config,
    )


def _update(
    context_factory: ContextFactory,
    account_id: str,
    field: str,
    server_config: str | None,
) -> None:
    current = _run(
        context_factory,
        lambda context: accounts.show_account(context=context, selector=account_id),
    )
    original_username = current.account.username
    changes: dict[str, str] = {}
    hint: list[str]
    if field == "username":
        value = widgets.prompt_text(
            message="New username",
            validator=lambda text: (
                None if text.strip() else "Username cannot be empty."
            ),
        )
        if value is None:
            return
        changes["username"] = value
        hint = ["--username", value]
    elif field == "role":
        value = _choose_role(context_factory=context_factory)
        if value is None:
            return
        changes["role"] = value
        hint = ["--role", value]
    else:
        value = _prompt_new_password()
        if value is None:
            return
        changes["password"] = value
        hint = ["--password-stdin"]

    preview = _run(
        context_factory,
        lambda context: accounts.update_account(
            context=context, selector=account_id, dry_run=True, **changes
        ),
    )
    confirmed = False
    if preview.demotes_last_admin:
        confirmed = (
            widgets.confirm(
                message=f"{preview.account.username} is the last ADMIN. Change anyway?",
                default=False,
                danger=True,
            )
            is True
        )
        if not confirmed:
            return
    result = _run(
        context_factory,
        lambda context: accounts.update_account(
            context=context,
            selector=account_id,
            confirmed_last_admin=confirmed,
            **changes,
        ),
    )
    fields = ", ".join(result.changed_fields) or "nothing (already up to date)"
    print(f"Updated {result.account.username}: {fields}.")
    if "role" in result.changed_fields:
        print_note(message=accounts.LIVE_SESSION_NOTE)
    command = "passwd" if field == "password" else "update"
    target_name = original_username if field == "username" else result.account.username
    _tip(arguments=[command, target_name, *hint], server_config=server_config)


def _delete(
    context_factory: ContextFactory,
    ids: list[str],
    server_config: str | None,
) -> None:
    plan = _run(
        context_factory,
        lambda context: accounts.plan_delete_accounts(context=context, selectors=ids),
    )
    if not plan.targets:
        result = accounts.BatchResult(failures=plan.failures)
    else:
        names = ", ".join(target.username for target in plan.targets)
        warning = " This removes the last ADMIN." if plan.removes_last_admin else ""
        if (
            widgets.confirm(
                message=f"Delete {names}?{warning}",
                default=False,
                danger=True,
            )
            is not True
        ):
            return
        result = _run(
            context_factory,
            lambda context: accounts.delete_accounts(
                context=context,
                selectors=[target.user_account_id for target in plan.targets],
                confirmed_last_admin=True,
            ),
        )
        result.failures = [*plan.failures, *result.failures]
    print(f"Deleted {len(result.successes)} accounts; {len(result.failures)} failed.")
    for failure in result.failures:
        print_error(message=f"{failure.identifier}: {failure.error}")
    if result.successes:
        print_note(message=accounts.LIVE_SESSION_NOTE)
        _tip(
            arguments=[
                "delete",
                *(item.identifier for item in result.successes),
                "--yes",
            ],
            server_config=server_config,
        )


def _actions(
    context_factory: ContextFactory,
    targets: list[str],
    server_config: str | None,
) -> None:
    options: list[tuple[str, str]] = [("create", "Create account")]
    if len(targets) == 1:
        options.extend(
            [
                ("username", "Change username"),
                ("role", "Change role"),
                ("password", "Change password"),
            ]
        )
    if targets:
        options.append(("delete", f"Delete {len(targets)} selected account(s)"))
    options.append(("back", "Back"))
    choice = widgets.select_one(message="Actions", options=options)
    if choice == "create":
        _create(context_factory=context_factory, server_config=server_config)
    elif choice in ("username", "role", "password"):
        _update(
            context_factory=context_factory,
            account_id=targets[0],
            field=choice,
            server_config=server_config,
        )
    elif choice == "delete":
        _delete(
            context_factory=context_factory,
            ids=targets,
            server_config=server_config,
        )


def run_account_browser(
    context_factory: ContextFactory, server_config: str | None
) -> int:
    widgets.require_interactive_tty(
        direct_command_hint="Use `consortium account list` or `show` instead."
    )
    state = BrowserState()
    while True:
        # Every pass re-queries the database; rows are display snapshots only.
        try:
            entries = _run(
                context_factory, lambda context: accounts.list_accounts(context=context)
            )
        except CLIError as error:
            print_error(message=str(error))
            return error.exit_code
        items = _items(entries=entries)
        action, item_id = widgets.run_list_browser(
            message="Accounts", items=items, state=state
        )
        if action == "cancel":
            return EXIT_CANCELLED
        if action == "back":
            return EXIT_OK
        if action == "refresh":
            continue
        try:
            if action == "open" and item_id is not None:
                _details(
                    context_factory=context_factory,
                    account_id=item_id,
                    server_config=server_config,
                )
            elif action == "actions":
                visible_ids = {item.id for item in state.filtered_items(items=items)}
                targets = sorted(state.selected_ids & visible_ids) or (
                    [item_id] if item_id is not None else []
                )
                _actions(
                    context_factory=context_factory,
                    targets=targets,
                    server_config=server_config,
                )
                state.selected_ids.clear()
        except CLIError as error:
            print_error(message=str(error))
