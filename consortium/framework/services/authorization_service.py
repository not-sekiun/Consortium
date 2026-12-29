import uuid
from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

from consortium.api.models.enums import UserPermissions

if TYPE_CHECKING:
    from consortium.framework.objects.role_objects import Role


class AuthorizationServiceProtocol(Protocol):
    """Manages roles and answers permission checks.

    Permission checks never wait on the database. Roles another process changes in the
    database take effect when the server is restarted.
    """

    @abstractmethod
    async def get_all_roles(self) -> list[Role]:
        """Returns every role, ordered by name.

        Raises:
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
