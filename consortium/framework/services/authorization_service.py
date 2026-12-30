import uuid
from abc import abstractmethod
from collections.abc import Collection
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import UserPermissions

if TYPE_CHECKING:
    from consortium.api.models.role_models import RoleSort
    from consortium.framework.objects.role_objects import Role


class AuthorizationServiceProtocol(Protocol):
    """Manages roles and answers permission checks.

    Permission checks never wait on the database. Roles another process changes in the
    database take effect when the server is restarted.
    """

    @abstractmethod
    async def get_all_roles(
        self,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: RoleSort = "name",
        limit: int | None = None,
        offset: int | None = None,
    ) -> list[Role]:
        """Returns the roles that match every filter, sorted and then paged.

        Without arguments, every role is returned, ordered by name.

        Args:
            ids: Only roles with these IDs. An empty collection matches no roles. IDs
                that no role has, and values that are not valid UUIDs, are left out.
            id_prefix: Only roles whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no roles.
            search: Only roles whose name or description contains this text, ignoring
                case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Roles with the same value are ordered by ID.
            limit: The most roles to return. When `None`, all matching roles are
                returned.
            offset: How many matching roles to skip, in the order of `sort`. Roles
                created, deleted or renamed between two calls can shift a page.

        Returns:
            The matching roles. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
            RolesDatabaseError: If reading the roles from the database fails.
        """

    @abstractmethod
    async def get_role(self, role_id: str | uuid.UUID) -> Role:
        """Returns a role by its ID.

        Raises:
            RoleIDNotFoundError: If no role has the given ID.
            RolesDatabaseError: If reading the role from the database fails.
        """

    @abstractmethod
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

    @abstractmethod
    async def update_role(
        self,
        role_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        permissions: list[UserPermissions] | None = None,
    ) -> Role:
        """Updates a role's name, description and/or permissions.

        Only fields that are not `None` are changed. Permission changes apply to every
        session holding the role from its next request.

        Emits a `USER_UPDATED` event for each session holding the role.

        Raises:
            EmptyRoleNameError: If `name` is empty or only whitespace.
            RoleIDNotFoundError: If no role has the given ID.
            RoleNameAlreadyExistsError: If another role already has the name.
            RolesDatabaseError: If writing the role to the database fails.
        """

    @abstractmethod
    async def delete_role(self, role_id: str | uuid.UUID) -> None:
        """Deletes a role that no user account holds.

        Emits a `USER_UPDATED` event for each session without an account that holds the
        role.

        Raises:
            RoleIDNotFoundError: If no role has the given ID.
            RoleInUseError: If user accounts still hold the role.
            RolesDatabaseError: If deleting the role from the database fails.
        """

    @abstractmethod
    def has_permission(self, role_id: uuid.UUID, permission: UserPermissions) -> bool:
        """Returns whether the role grants the permission.

        A role with `UserPermissions.ALL` grants every permission.

        A role that no longer exists, or that another process created since the server
        started, grants nothing.
        """
