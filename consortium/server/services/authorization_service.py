import asyncio
import uuid
from collections.abc import Collection
from typing import TYPE_CHECKING

from loguru import logger

from consortium.api.models.enums import UserPermissions
from consortium.api.models.role_models import RoleSort
from consortium.framework._core.logger_type import LoggerType
from consortium.framework.objects.role_objects import Role
from consortium.framework.service_exceptions.authorization_service_exceptions import (
    EmptyRoleNameError,
    RoleIDNotFoundError,
    RoleInUseError,
    RoleNameAlreadyExistsError,
    RolesDatabaseError,
)
from consortium.framework.services.authorization_service import (
    AuthorizationServiceProtocol,
)
from consortium.server.database.roles_database import RolesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.utils.collection_utils import check_page
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.uuid_utils import (
    canonicalize_uuid,
    normalize_uuid,
    parse_uuids,
)

if TYPE_CHECKING:
    from consortium.server.services.users_service import UsersService


class AuthorizationService(AuthorizationServiceProtocol):
    def __init__(
        self, users_service: UsersService, roles_database: RolesDatabase
    ) -> None:
        self._users_service = users_service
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
    async def get_all_roles(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: RoleSort = "name",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Role]:
        check_page(limit=limit, offset=offset)
        parsed_ids = None if ids is None else parse_uuids(values=ids)
        try:
            return await self._roles_database.get_all(
                ids=parsed_ids,
                id_prefix=id_prefix,
                search=search,
                sort=sort,
                limit=limit,
                offset=offset,
            )
        except BaseDatabaseError as exc:
            raise RolesDatabaseError(
                operation="retrieve all roles",
                underlying_error=exc.message,
            ) from exc

    @log_and_propagate_error_on_service_method
    async def get_role(self, role_id: str | uuid.UUID) -> Role:
        parsed_role_id = _parse_role_id(role_id=role_id)
        role = None
        if parsed_role_id is not None:
            try:
                role = await self._roles_database.find(role_id=parsed_role_id)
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
        if not name.strip():
            raise EmptyRoleNameError()
        async with self._roles_lock:
            try:
                role = await self._roles_database.create(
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
    async def update_role(
        self,
        role_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        permissions: list[UserPermissions] | None = None,
    ) -> Role:
        if name is not None and not name.strip():
            raise EmptyRoleNameError()
        parsed_role_id = _parse_role_id(role_id=role_id)
        role = None
        async with self._roles_lock:
            if parsed_role_id is not None:
                try:
                    role = await self._roles_database.update(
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
        self._publish_users_updated(role_id=role.role_id)
        self._logger.info("Updated role: {}", role)
        return role

    @log_and_propagate_error_on_service_method
    async def delete_role(self, role_id: str | uuid.UUID) -> None:
        parsed_role_id = _parse_role_id(role_id=role_id)
        deleted = False
        async with self._roles_lock:
            if parsed_role_id is not None:
                try:
                    deleted = await self._roles_database.delete(role_id=parsed_role_id)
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
        # Sessions without an account can still hold the role.
        self._publish_users_updated(role_id=parsed_role_id)
        self._logger.info("Deleted role: {}", normalize_uuid(value=role_id))

    def _publish_users_updated(self, role_id: uuid.UUID) -> None:
        self._users_service.publish_updated(
            users=[
                user
                for user in self._users_service.get_all()
                if user.role.role_id == role_id
            ]
        )

    def has_permission(self, role_id: uuid.UUID, permission: UserPermissions) -> bool:
        granted = self._role_permissions.get(role_id, frozenset())
        return permission in granted or UserPermissions.ALL in granted


def _parse_role_id(role_id: str | uuid.UUID) -> uuid.UUID | None:
    canonical_role_id = canonicalize_uuid(value=role_id)
    return None if canonical_role_id is None else uuid.UUID(canonical_role_id)
