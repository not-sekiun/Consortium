import asyncio
import uuid

from loguru import logger

from consortium.api.models.enums import UserPermissions
from consortium.server.database.roles_database import RolesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.exceptions.service_exceptions.authorization_service_exceptions import (
    EmptyRoleNameError,
    RoleIDNotFoundError,
    RoleInUseError,
    RoleNameAlreadyExistsError,
    RolesDatabaseError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.role_objects import Role
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import canonicalize_uuid, normalize_uuid


class AuthorizationService:
    """Owns the roles stored in the database and answers permission checks.

    Permission checks are served from a copy of every role's permissions that `load_roles`
    reads from the database, so they never wait on it. Roles another process changes in
    the database take effect on the next `load_roles`, which the server calls when it
    starts.
    """

    def __init__(self, roles_database: RolesDatabase) -> None:
        self._roles_database = roles_database
        self._role_permissions: dict[uuid.UUID, frozenset[UserPermissions]] = {}
        # Serializes role writes so the permissions copy is updated in the same order
        # the writes reach the database.
        self._roles_lock = asyncio.Lock()
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Authorization Service"

    def __repr__(self) -> str:
        return "AuthorizationService()"

    @log_and_propagate_error_on_service_method
    async def load_roles(self) -> None:
        """Reloads the permissions `has_permission` checks from the database.

        Raises:
            RolesDatabaseError: If reading the roles from the database fails.
        """
        # Holding the lock keeps a role write from landing between the read and the
        # assignment, which would otherwise be overwritten by the older snapshot.
        async with self._roles_lock:
            roles = await self.get_all_roles()
            self._role_permissions = {
                role.role_id: frozenset(role.permissions) for role in roles
            }
        self._logger.debug("Loaded role permissions ({} role(s))", len(roles))

    @log_and_propagate_error_on_service_method
    async def get_all_roles(self) -> list[Role]:
        """Returns every role, ordered by name.

        Raises:
            RolesDatabaseError: If reading the roles from the database fails.
        """
        try:
            return await self._roles_database.get_all_roles()
        except BaseDatabaseError as exc:
            raise RolesDatabaseError(
                operation="retrieve all roles",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def get_role_by_role_id(self, role_id: str | uuid.UUID) -> Role:
        """Returns a role by its ID.

        Raises:
            RoleIDNotFoundError: If no role has the given ID.
            RolesDatabaseError: If reading the role from the database fails.
        """
        parsed_role_id = _parse_role_id(role_id=role_id)
        role = None
        if parsed_role_id is not None:
            try:
                role = await self._roles_database.get_role_by_role_id(
                    role_id=parsed_role_id
                )
            except BaseDatabaseError as exc:
                raise RolesDatabaseError(
                    operation="retrieve the role",
                    underlying_error=exc.message,
                ) from exc
        if role is None:
            raise RoleIDNotFoundError(role_id=normalize_uuid(value=role_id))
        return role

    @log_and_propagate_error_on_service_method
    async def create_role(
        self, name: str, description: str, permissions: list[UserPermissions]
    ) -> Role:
        """Creates a role.

        Args:
            name: The role's name. Must be unique and not empty or only whitespace.
            description: What the role is for.
            permissions: The permissions the role grants.

        Raises:
            EmptyRoleNameError: If `name` is empty or only whitespace.
            RoleNameAlreadyExistsError: If another role already has the name.
            RolesDatabaseError: If writing the role to the database fails.
        """
        if not name.strip():
            raise EmptyRoleNameError()
        async with self._roles_lock:
            try:
                role = await self._roles_database.create_role(
                    name=name,
                    description=description,
                    permissions=sorted(set(permissions)),
                )
            except DatabaseIntegrityError:
                raise RoleNameAlreadyExistsError(name=name) from None
            except BaseDatabaseError as exc:
                raise RolesDatabaseError(
                    operation="create the role", underlying_error=exc.message
                ) from exc
            self._role_permissions[role.role_id] = frozenset(role.permissions)
        self._logger.info("Created role: {}", role)
        return role

    @log_and_propagate_error_on_service_method
    async def update_role_by_role_id(
        self,
        role_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        permissions: list[UserPermissions] | None = None,
    ) -> Role:
        """Updates a role's name, description and/or permissions.

        Only fields that are not `None` are changed. Permission changes apply to every
        session holding the role from its next request.

        Raises:
            EmptyRoleNameError: If `name` is empty or only whitespace.
            RoleIDNotFoundError: If no role has the given ID.
            RoleNameAlreadyExistsError: If another role already has the name.
            RolesDatabaseError: If writing the role to the database fails.
        """
        if name is not None and not name.strip():
            raise EmptyRoleNameError()
        parsed_role_id = _parse_role_id(role_id=role_id)
        role = None
        async with self._roles_lock:
            if parsed_role_id is not None:
                try:
                    role = await self._roles_database.update_role_by_role_id(
                        role_id=parsed_role_id,
                        name=name,
                        description=description,
                        permissions=None
                        if permissions is None
                        else sorted(set(permissions)),
                    )
                except DatabaseIntegrityError:
                    raise RoleNameAlreadyExistsError(name=str(name)) from None
                except BaseDatabaseError as exc:
                    raise RolesDatabaseError(
                        operation="update the role", underlying_error=exc.message
                    ) from exc
            if role is None:
                raise RoleIDNotFoundError(role_id=normalize_uuid(value=role_id))
            self._role_permissions[role.role_id] = frozenset(role.permissions)
        self._logger.info("Updated role: {}", role)
        return role

    @log_and_propagate_error_on_service_method
    async def delete_role_by_role_id(self, role_id: str | uuid.UUID) -> None:
        """Deletes a role that no user account holds.

        Raises:
            RoleIDNotFoundError: If no role has the given ID.
            RoleInUseError: If user accounts still hold the role.
            RolesDatabaseError: If deleting the role from the database fails.
        """
        parsed_role_id = _parse_role_id(role_id=role_id)
        deleted = False
        async with self._roles_lock:
            if parsed_role_id is not None:
                try:
                    deleted = await self._roles_database.delete_role_by_role_id(
                        role_id=parsed_role_id
                    )
                except DatabaseIntegrityError:
                    raise RoleInUseError(
                        role_id=normalize_uuid(value=role_id)
                    ) from None
                except BaseDatabaseError as exc:
                    raise RolesDatabaseError(
                        operation="delete the role", underlying_error=exc.message
                    ) from exc
            if not deleted:
                raise RoleIDNotFoundError(role_id=normalize_uuid(value=role_id))
            self._role_permissions.pop(parsed_role_id, None)
        self._logger.info("Deleted role: {}", normalize_uuid(value=role_id))

    def has_permission(self, role_id: uuid.UUID, permission: UserPermissions) -> bool:
        """Returns whether the role grants the permission.

        A role that no longer exists, or did not exist at the last `load_roles`, grants
        nothing.
        """
        return permission in self._role_permissions.get(role_id, frozenset())


def _parse_role_id(role_id: str | uuid.UUID) -> uuid.UUID | None:
    canonical_role_id = canonicalize_uuid(value=role_id)
    return None if canonical_role_id is None else uuid.UUID(canonical_role_id)
