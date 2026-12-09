from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace

from consortium.api.models.enums import UserPermissions
from consortium.cli.context import CLIContext
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.exceptions.service_exceptions.authorization_service_exceptions import (
    RoleIDNotFoundError,
    RoleManagementError,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.objects.role_objects import Role
from consortium.server.server_services import ServerServices


@dataclass
class RoleEntry:
    role_id: str | None
    name: str
    description: str
    permissions: list[str]


@dataclass
class RoleUpdateResult:
    role: RoleEntry
    changed_fields: list[str] = field(default_factory=list)


def _entry(role: Role) -> RoleEntry:
    return RoleEntry(
        role_id=str(role.role_id),
        name=role.name,
        description=role.description,
        permissions=[str(permission) for permission in role.permissions],
    )


@contextmanager
def _translate_service_errors() -> Generator[None]:
    try:
        yield
    except (RoleIDNotFoundError, RoleManagementError) as error:
        raise CLIUsageError(error.message or str(error)) from error
    except BaseServiceError as error:
        raise CLIOperationError(error.message or str(error)) from error


async def _open_services(context: CLIContext) -> ServerServices:
    with _translate_service_errors():
        return await context.open_database()


async def list_roles(context: CLIContext) -> list[Role]:
    services = await _open_services(context=context)
    with _translate_service_errors():
        return await services.authorization_service.get_all_roles()


NO_ROLES_MESSAGE = "No roles exist. Create one with `consortium role create`."


def available_roles(roles: list[Role]) -> str:
    return ", ".join(role.name for role in roles) or "none"


def resolve_role(roles: list[Role], selector: str) -> Role:
    """Returns the role named `selector` (or with that ID); otherwise fails listing the
    available roles."""
    for role in roles:
        if selector in (role.name, str(role.role_id)):
            return role
    raise CLIUsageError(
        f"Unknown role '{selector}'. Available roles: {available_roles(roles=roles)}."
    )


def _require_name_available(
    roles: list[Role], name: str, role: Role | None = None
) -> None:
    # Checked here as well as by the service so that dry runs report the same errors.
    if not name.strip():
        raise CLIUsageError("A role name cannot be empty.")
    if any(other.name == name and other != role for other in roles):
        raise CLIUsageError(f"A role named '{name}' already exists.")


def parse_permissions(names: list[str]) -> list[UserPermissions]:
    """Converts permission names, failing with the full list when any is unknown."""
    unknown = [name for name in names if name not in UserPermissions]
    if unknown:
        raise CLIUsageError(
            f"Unknown permission(s): {', '.join(unknown)}. Available permissions: "
            f"{', '.join(UserPermissions)}."
        )
    return sorted({UserPermissions(name) for name in names})


async def list_role_entries(context: CLIContext) -> list[RoleEntry]:
    return [_entry(role=role) for role in await list_roles(context=context)]


async def show_role(context: CLIContext, selector: str) -> RoleEntry:
    roles = await list_roles(context=context)
    return _entry(role=resolve_role(roles=roles, selector=selector))


async def create_role(
    context: CLIContext,
    name: str,
    description: str,
    permissions: list[str],
    dry_run: bool = False,
) -> RoleEntry:
    parsed_permissions = parse_permissions(names=permissions)
    _require_name_available(roles=await list_roles(context=context), name=name)
    if dry_run:
        return RoleEntry(
            role_id=None,
            name=name,
            description=description,
            permissions=[str(permission) for permission in parsed_permissions],
        )
    services = await _open_services(context=context)
    with _translate_service_errors():
        role = await services.authorization_service.create_role(
            name=name, description=description, permissions=parsed_permissions
        )
    return _entry(role=role)


async def update_role(
    context: CLIContext,
    selector: str,
    name: str | None = None,
    description: str | None = None,
    permissions: list[str] | None = None,
    dry_run: bool = False,
) -> RoleUpdateResult:
    if name is None and description is None and permissions is None:
        raise CLIUsageError(
            "Nothing to update; supply --name, --description, --permission or "
            "--clear-permissions."
        )
    parsed_permissions = (
        None if permissions is None else parse_permissions(names=permissions)
    )
    roles = await list_roles(context=context)
    role = resolve_role(roles=roles, selector=selector)
    if name is not None:
        _require_name_available(roles=roles, name=name, role=role)
    changes = {
        "name": None if name == role.name else name,
        "description": None if description == role.description else description,
        "permissions": None
        if parsed_permissions == list(role.permissions)
        else parsed_permissions,
    }
    changed_fields = [
        field_name for field_name, value in changes.items() if value is not None
    ]
    if dry_run or not changed_fields:
        projected = replace(
            role,
            **{
                key: tuple(value) if key == "permissions" else value
                for key, value in changes.items()
                if value is not None
            },
        )
        return RoleUpdateResult(
            role=_entry(role=projected), changed_fields=changed_fields
        )
    services = await _open_services(context=context)
    with _translate_service_errors():
        updated = await services.authorization_service.update_role_by_role_id(
            role_id=role.role_id,
            name=changes["name"],
            description=changes["description"],
            permissions=changes["permissions"],
        )
    return RoleUpdateResult(role=_entry(role=updated), changed_fields=changed_fields)


async def plan_delete_role(context: CLIContext, selector: str) -> RoleEntry:
    """Returns the role `delete_role` would delete, failing as it would."""
    role = await _deletable_role(context=context, selector=selector)
    return _entry(role=role)


async def _deletable_role(context: CLIContext, selector: str) -> Role:
    role = resolve_role(roles=await list_roles(context=context), selector=selector)
    services = await _open_services(context=context)
    with _translate_service_errors():
        accounts = await services.user_accounts_service.get_all_user_accounts()
    holders = sorted(
        account.username for account in accounts if account.role.role_id == role.role_id
    )
    if holders:
        raise CLIUsageError(
            f"Cannot delete role '{role.name}': user accounts still hold it "
            f"({', '.join(holders)}). Move them to another role first."
        )
    return role


async def delete_role(
    context: CLIContext, selector: str, dry_run: bool = False
) -> RoleEntry:
    role = await _deletable_role(context=context, selector=selector)
    if not dry_run:
        services = await _open_services(context=context)
        with _translate_service_errors():
            await services.authorization_service.delete_role_by_role_id(
                role_id=role.role_id
            )
    return _entry(role=role)
