import re
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field

from pydantic import ValidationError

from consortium.cli.context import CLIContext
from consortium.cli.operations.components import BatchResult, ItemFailure, ItemSuccess
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions import (
    EmptyUserAccountPasswordError,
    EmptyUserAccountUsernameError,
    InvalidUserAccountRoleError,
    UserAccountNotFoundError,
)
from consortium.server.models.user_account_models import UserAccountModel
from consortium.server.services.user_accounts_service import UserAccountsService

ADMIN_ROLE = "ADMIN"
DEFAULT_ROLE = "SPECTATOR"
MINIMUM_PREFIX_LENGTH = 4
LIVE_SESSION_NOTE = (
    "Account changes are saved to the database immediately, but sessions already "
    "active on a running server are not revoked until they expire or the server "
    "restarts. Use the REST API to revoke sessions immediately."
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
    demotes_last_admin: bool = False


@dataclass
class AccountDeletePlan:
    targets: list[AccountEntry] = field(default_factory=list)
    removes_last_admin: bool = False
    failures: list[ItemFailure] = field(default_factory=list)


@dataclass
class AccountDeleteResult(BatchResult):
    removes_last_admin: bool = False


class LastAdminConfirmationRequired(CLIUsageError):
    """Raised when a change would remove the last ADMIN without confirmation."""


def _entry(account: UserAccountModel) -> AccountEntry:
    return AccountEntry(
        user_account_id=str(account.user_account_id),
        username=account.username,
        role=account.role,
    )


@contextmanager
def _translate_service_errors() -> Generator[None]:
    try:
        yield
    except (
        UserAccountNotFoundError,
        InvalidUserAccountRoleError,
        EmptyUserAccountUsernameError,
        EmptyUserAccountPasswordError,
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


def _valid_roles(context: CLIContext) -> dict[str, set[str]]:
    return context.get_server_services().authorization_service.get_all_roles()


def _validate_role(context: CLIContext, role: str) -> None:
    roles = _valid_roles(context=context)
    if role not in roles:
        raise CLIUsageError(
            f"Unknown role '{role}'. Valid roles: {', '.join(sorted(roles))}."
        )


async def _all_accounts(service: UserAccountsService) -> list[UserAccountModel]:
    with _translate_service_errors():
        accounts = await service.get_all_user_accounts()
    return sorted(accounts, key=lambda account: account.username)


def _resolve(accounts: list[UserAccountModel], selector: str) -> UserAccountModel:
    for account in accounts:
        if account.username == selector:
            return account
    matches: list[UserAccountModel] = []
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


def _admin_ids(accounts: list[UserAccountModel]) -> set[uuid.UUID]:
    return {
        account.user_account_id for account in accounts if account.role == ADMIN_ROLE
    }


async def list_accounts(
    context: CLIContext, role: str | None = None
) -> list[AccountEntry]:
    if role is not None:
        _validate_role(context=context, role=role)
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    return [_entry(account) for account in accounts if role in (None, account.role)]


async def show_account(
    context: CLIContext, selector: str, include_permissions: bool = False
) -> AccountDetails:
    service = await _open_service(context=context)
    account = _resolve(accounts=await _all_accounts(service=service), selector=selector)
    permissions = None
    if include_permissions:
        permissions = sorted(_valid_roles(context=context).get(account.role, set()))
    return AccountDetails(account=_entry(account), permissions=permissions)


async def create_account(
    context: CLIContext,
    username: str,
    password: str | None,
    role: str = DEFAULT_ROLE,
    dry_run: bool = False,
) -> AccountEntry:
    if not username or not username.strip():
        raise CLIUsageError("Username cannot be empty.")
    if password == "" or (password is None and not dry_run):
        raise CLIUsageError("Password cannot be empty.")
    _validate_role(context=context, role=role)
    service = await _open_service(context=context)
    if dry_run:
        accounts = await _all_accounts(service=service)
        if any(account.username == username for account in accounts):
            raise CLIOperationError(
                f"A user account with the username '{username}' already exists."
            )
        return AccountEntry(user_account_id=None, username=username, role=role)
    with _translate_service_errors():
        if password is None:
            raise CLIUsageError("Password cannot be empty.")
        account = await service.create_user_account(
            username=username, password=password, role=role
        )
    return _entry(account)


async def update_account(
    context: CLIContext,
    selector: str,
    username: str | None = None,
    role: str | None = None,
    password: str | None = None,
    dry_run: bool = False,
    confirmed_last_admin: bool = False,
) -> AccountUpdateResult:
    if username is None and role is None and password is None:
        raise CLIUsageError(
            "Nothing to update; supply --username, --role or a password."
        )
    if username is not None and not username.strip():
        raise CLIUsageError("Username cannot be empty.")
    if password == "":
        raise CLIUsageError("Password cannot be empty.")
    if role is not None:
        _validate_role(context=context, role=role)
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    account = _resolve(accounts=accounts, selector=selector)
    changed = []
    if username is not None and username != account.username:
        changed.append("username")
    if role is not None and role != account.role:
        changed.append("role")
    if password is not None and password != account.password:
        changed.append("password")
    demotes = (
        "role" in changed
        and account.role == ADMIN_ROLE
        and _admin_ids(accounts) == {account.user_account_id}
    )
    if demotes and not confirmed_last_admin and not dry_run:
        raise LastAdminConfirmationRequired(
            f"'{account.username}' is the last {ADMIN_ROLE} account; changing its "
            "role would leave no administrator. Confirmation is required."
        )
    if dry_run:
        projected = AccountEntry(
            user_account_id=str(account.user_account_id),
            username=username if username is not None else account.username,
            role=role if role is not None else account.role,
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
            demotes_last_admin=demotes,
        )
    with _translate_service_errors():
        updated = await service.update_user_account_by_user_account_id(
            user_account_id=account.user_account_id,
            username=username,
            password=password,
            role=role,
        )
    return AccountUpdateResult(
        account=_entry(updated), changed_fields=changed, demotes_last_admin=demotes
    )


async def plan_delete_accounts(
    context: CLIContext, selectors: list[str]
) -> AccountDeletePlan:
    if not selectors:
        raise CLIUsageError("Specify at least one account to delete.")
    service = await _open_service(context=context)
    accounts = await _all_accounts(service=service)
    plan = AccountDeletePlan()
    targets: dict[uuid.UUID, UserAccountModel] = {}
    for selector in selectors:
        try:
            account = _resolve(accounts=accounts, selector=selector)
        except CLIUsageError as error:
            plan.failures.append(ItemFailure(identifier=selector, error=str(error)))
            continue
        targets[account.user_account_id] = account
    plan.targets = [_entry(account) for account in targets.values()]
    admins = _admin_ids(accounts)
    plan.removes_last_admin = bool(admins & targets.keys()) and not (
        admins - targets.keys()
    )
    return plan


async def delete_accounts(
    context: CLIContext,
    selectors: list[str],
    confirmed_last_admin: bool = False,
) -> BatchResult:
    """Deletes the selected accounts, re-resolving them against current state."""
    plan = await plan_delete_accounts(context=context, selectors=selectors)
    result = BatchResult(failures=list(plan.failures))
    if plan.removes_last_admin and not confirmed_last_admin:
        raise LastAdminConfirmationRequired(
            f"This would delete the last {ADMIN_ROLE} account. Confirmation is required."
        )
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
    return result
