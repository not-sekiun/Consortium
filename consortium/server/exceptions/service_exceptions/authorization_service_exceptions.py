"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AuthorizationServiceError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.AuthorizationServiceError]
        - [`RolesDatabaseError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.RolesDatabaseError]
        - [`RoleIDNotFoundError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.RoleIDNotFoundError]
        - [`RoleManagementError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.RoleManagementError]
            - [`EmptyRoleNameError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.EmptyRoleNameError]
            - [`RoleNameAlreadyExistsError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.RoleNameAlreadyExistsError]
            - [`RoleInUseError`][consortium.server.exceptions.service_exceptions.authorization_service_exceptions.RoleInUseError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AuthorizationServiceError(BaseServiceError):
    """Base exception for all errors that occur within the authorization service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "AUTHORIZATION_SERVICE_ERROR"


class RolesDatabaseError(AuthorizationServiceError):
    """Raised when a roles database operation fails."""

    code = "ROLES_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str):
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class RoleIDNotFoundError(AuthorizationServiceError):
    """Raised when no role has the requested role ID."""

    code = "ROLE_ID_NOT_FOUND_ERROR"

    def __init__(self, role_id: str):
        super().__init__(
            message=f"Failed to find the requested role. No role has the ID '{role_id}'.",
            detail={"role_id": role_id},
        )


class RoleManagementError(AuthorizationServiceError):
    """Base exception for a rejected attempt to create, modify or delete a role."""

    code = "ROLE_MANAGEMENT_ERROR"


class EmptyRoleNameError(RoleManagementError):
    """Raised when creating or renaming a role with an empty or whitespace-only name."""

    code = "EMPTY_ROLE_NAME_ERROR"

    def __init__(self) -> None:
        super().__init__(message="Failed to save the role. The name cannot be empty.")


class RoleNameAlreadyExistsError(RoleManagementError):
    """Raised when creating or renaming a role with a name another role already has."""

    code = "ROLE_NAME_ALREADY_EXISTS_ERROR"

    def __init__(self, name: str) -> None:
        super().__init__(
            message=(
                f"Failed to save the role. The name '{name}' is already used by "
                "another role."
            ),
            detail={"name": name},
        )


class RoleInUseError(RoleManagementError):
    """Raised when deleting a role that user accounts still hold."""

    code = "ROLE_IN_USE_ERROR"

    def __init__(self, role_id: str) -> None:
        super().__init__(
            message=(
                f"Failed to delete the role '{role_id}'. User accounts still hold it; "
                "move them to another role first."
            ),
            detail={"role_id": role_id},
        )
