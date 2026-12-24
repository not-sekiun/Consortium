import re
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from pydantic import ValidationError

from consortium.api.models.user_account_models import (
    MAX_PASSWORD_LENGTH,
    USERNAME_PATTERN,
)
from consortium.cli.context import CLIContext
from consortium.cli.operations import roles
from consortium.cli.operations.extensions import BatchResult, ItemFailure, ItemSuccess
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    InvalidUserAccountRoleError,
    InvalidUserAccountUsernameError,
    UserAccountNotFoundError,
    UserAccountPasswordTooLongError,
)
from consortium.server.objects.role_objects import Role
from consortium.server.objects.user_account_objects import UserAccount
from consortium.server.services.user_accounts_service import UserAccountsService

MINIMUM_PREFIX_LENGTH = 4
LIVE_SESSION_NOTE = (
    "Account changes are saved to the database immediately, but sessions already "
    "active on a running server are not revoked until they expire or the server "
    "restarts. Use the REST API to revoke sessions immediately."
)
NO_ACCOUNTS_WARNING = (
    "No user accounts remain, so nobody can log in to the server. Create one with "
    "`consortium account create`."
)
NO_ACCOUNTS_WARNING_DRY_RUN = (
    "This would leave no user accounts, so nobody could log in to the server."
)
_PREFIX_PATTERN = re.compile(r"[0-9a-fA-F-]+")


@dataclass
class AccountEntry:
    """A user account for display. Never carries the password."""

    user_account_id: str | None
    username: str
    role: str


@dataclass
class AccountDetails:
    account: AccountEntry
    permissions: list[str] | None = None


@dataclass
class AccountUpdateResult:
    account: AccountEntry
    changed_fields: list[str] = field(default_factory=list)
    dry_run: bool = False


@dataclass
class AccountDeletePlan:
    targets: list[AccountEntry] = field(default_factory=list)
    leaves_no_accounts: bool = False
    failures: list[ItemFailure] = field(default_factory=list)


@dataclass
class AccountDeleteResult(BatchResult):
    no_accounts_remain: bool = False


# What is wrong with a username, or None. Also validates the interactive prompts, and a dry
# run, which never gets to the service's own check.
def username_problem(username: str) -> str | None:
    if re.fullmatch(USERNAME_PATTERN, username):
        return None
    return (
        "The username can only contain printable ASCII characters, and cannot be empty "
        "or start or end with a space."
    )


def _check_username(username: str) -> None:
    problem = username_problem(username=username)
    if problem is not None:
        raise CLIUsageError(problem)


def _check_password_length(password: str | None) -> None:
    # The message never includes the password itself.
    if password is not None and len(password) > MAX_PASSWORD_LENGTH:
        raise CLIUsageError(
            f"The password is too long (the maximum is {MAX_PASSWORD_LENGTH} "
            "characters)."
        )


def _entry(account: UserAccount) -> AccountEntry:
    return AccountEntry(
        user_account_id=str(account.user_account_id),
        username=account.username,
        role=account.role.name,
    )


@contextmanager
def _translate_service_errors() -> Generator[None]:
    try:
        yield
    except (
        UserAccountNotFoundError,
        InvalidUserAccountRoleError,
        InvalidUserAccountUsernameError,
        EmptyUserAccountPasswordError,
        UserAccountPasswordTooLongError,
    ) as error:
        raise CLIUsageError(error.message or str(error)) from error
    except BaseServiceError as error:
        raise CLIOperationError(error.message or str(error)) from error
    except (ValidationError, ValueError) as error:
        raise CLIOperationError(str(error)) from error


async def _open_service(context: CLIContext) -> UserAccountsService:
    with _translate_service_errors():
        services = await context.open_database()
    return services.user_accounts_service


async def require_role(context: CLIContext, role: str | None) -> Role:
    """Returns the role named `role` (or with that ID); otherwise fails listing the
    available roles."""
    available = await roles.list_roles(context=context)
    if role is None:
        raise CLIUsageError(
            "A role is required (--role). Available roles: "
            f"{roles.available_roles(roles=available)}."
        )
    return roles.resolve_role(roles=available, selector=role)


async def _all_accounts(service: UserAccountsService) -> list[UserAccount]:
    with _translate_service_errors():
        accounts = await service.get_all_user_accounts()
    return sorted(accounts, key=lambda account: account.username)


def _resolve(accounts: list[UserAccount], selector: str) -> UserAccount:
    for account in accounts:
        if account.username == selector:
            return account
    matches: list[UserAccount] = []
    if len(selector) >= MINIMUM_PREFIX_LENGTH and _PREFIX_PATTERN.fullmatch(selector):
        prefix = selector.lower()
        try:
            prefix = str(uuid.UUID(selector))
        except ValueError:
            pass
        matches = [
            account
            for account in accounts
            if str(account.user_account_id).startswith(prefix)
        ]
    if not matches:
        if 0 < len(selector) < MINIMUM_PREFIX_LENGTH and _PREFIX_PATTERN.fullmatch(
            selector
        ):
            raise CLIUsageError(
                f"No account matches '{selector}'. UUID prefixes must be at least "
                f"{MINIMUM_PREFIX_LENGTH} characters."
            )
        raise CLIUsageError(f"No account matches '{selector}'.")
    if len(matches) > 1:
        listing = ", ".join(
            f"{account.username} ({account.user_account_id})" for account in matches
        )
        raise CLIUsageError(f"'{selector}' is ambiguous. Matches: {listing}.")
    return matches[0]


async def list_accounts(
    context: CLIContext, role: str | None = None
) -> list[AccountEntry]:
    role_id = None
    if role is not None:
        role_id = (await require_role(context=context, role=role)).role_id
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    return [
        _entry(account)
        for account in accounts
        if role_id in (None, account.role.role_id)
    ]


async def show_account(
    context: CLIContext, selector: str, include_permissions: bool = False
) -> AccountDetails:
    service = await _open_service(context=context)
    account = _resolve(accounts=await _all_accounts(service=service), selector=selector)
    permissions = None
    if include_permissions:
        with _translate_service_errors():
            services = await context.open_database()
            role = await services.authorization_service.get_role_by_role_id(
                role_id=account.role.role_id
            )
        permissions = sorted(role.permissions)
    return AccountDetails(account=_entry(account), permissions=permissions)


async def create_account(
    context: CLIContext,
    username: str,
    password: str | None,
    role: str | None,
    dry_run: bool = False,
) -> AccountEntry:
    resolved_role = await require_role(context=context, role=role)
    _check_username(username=username)
    if password == "" or (password is None and not dry_run):
        raise CLIUsageError("Password cannot be empty.")
    _check_password_length(password=password)
    service = await _open_service(context=context)
    if dry_run:
        accounts = await _all_accounts(service=service)
        if any(account.username == username for account in accounts):
            raise CLIOperationError(
                f"A user account with the username '{username}' already exists."
            )
        return AccountEntry(
            user_account_id=None, username=username, role=resolved_role.name
        )
    with _translate_service_errors():
        if password is None:
            raise CLIUsageError("Password cannot be empty.")
        account = await service.create_user_account(
            username=username, password=password, role_id=resolved_role.role_id
        )
    return _entry(account)


async def update_account(
    context: CLIContext,
    selector: str,
    username: str | None = None,
    role: str | None = None,
    password: str | None = None,
    dry_run: bool = False,
) -> AccountUpdateResult:
    if username is None and role is None and password is None:
        raise CLIUsageError(
            "Nothing to update; supply --username, --role or a password."
        )
    if username is not None:
        _check_username(username=username)
    if password == "":
        raise CLIUsageError("Password cannot be empty.")
    _check_password_length(password=password)
    resolved_role = (
        None if role is None else await require_role(context=context, role=role)
    )
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    account = _resolve(accounts=accounts, selector=selector)
    changed = []
    if username is not None and username != account.username:
        changed.append("username")
    if resolved_role is not None and resolved_role.role_id != account.role.role_id:
        changed.append("role")
    if dry_run:
        if password is not None and not await service.password_matches(
            account, password
        ):
            changed.append("password")
        projected = AccountEntry(
            user_account_id=str(account.user_account_id),
            username=username if username is not None else account.username,
            role=resolved_role.name if resolved_role is not None else account.role.name,
        )
        if "username" in changed and any(
            other.username == username
            and other.user_account_id != account.user_account_id
            for other in accounts
        ):
            raise CLIOperationError(
                f"A user account with the username '{username}' already exists."
            )
        return AccountUpdateResult(
            account=projected,
            changed_fields=changed,
            dry_run=True,
        )
    with _translate_service_errors():
        updated = await service.update_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
            username=username,
            password=password,
            role_id=None if resolved_role is None else resolved_role.role_id,
        )
    if updated.password_hash != account.password_hash:
        changed.append("password")
    return AccountUpdateResult(account=_entry(updated), changed_fields=changed)


async def plan_delete_accounts(
    context: CLIContext, selectors: list[str]
) -> AccountDeletePlan:
    if not selectors:
        raise CLIUsageError("Specify at least one account to delete.")
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    plan = AccountDeletePlan()
    targets: dict[uuid.UUID, UserAccount] = {}
    for selector in selectors:
        try:
            account = _resolve(accounts=accounts, selector=selector)
        except CLIUsageError as error:
            plan.failures.append(ItemFailure(identifier=selector, error=str(error)))
            continue
        targets[account.user_account_id] = account
    plan.targets = [_entry(account) for account in targets.values()]
    plan.leaves_no_accounts = bool(targets) and len(targets) == len(accounts)
    return plan


async def delete_accounts(
    context: CLIContext, selectors: list[str]
) -> AccountDeleteResult:
    """Deletes the selected accounts, re-resolving them against current state."""
    plan = await plan_delete_accounts(context=context, selectors=selectors)
    result = AccountDeleteResult(failures=list(plan.failures))
    service = await _open_service(context=context)
    for target in plan.targets:
        try:
            with _translate_service_errors():
                await service.delete_user_account_by_user_account_id(
                    user_account_id=target.user_account_id
                )
        except (CLIOperationError, CLIUsageError) as error:
            result.failures.append(
                ItemFailure(identifier=target.username, error=str(error))
            )
        else:
            result.successes.append(
                ItemSuccess(identifier=target.username, changed=True)
            )
    result.no_accounts_remain = not await _all_accounts(service=service)
    return result
