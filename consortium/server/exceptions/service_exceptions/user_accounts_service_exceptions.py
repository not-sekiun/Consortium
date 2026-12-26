"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`UserAccountsServiceError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountsServiceError]
        - [`UserAccountsDatabaseError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountsDatabaseError]
        - [`UserAccountNotFoundError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountNotFoundError]
            - [`UserAccountIDNotFoundError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountIDNotFoundError]
            - [`UserAccountUsernameNotFoundError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountUsernameNotFoundError]
        - [`UserAccountAuthenticationError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountAuthenticationError]
        - [`UserAccountManagementError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountManagementError]
            - [`UserAccountUsernameAlreadyExistsError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountUsernameAlreadyExistsError]
            - [`InvalidUserAccountUsernameError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.InvalidUserAccountUsernameError]
            - [`EmptyUserAccountPasswordError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.EmptyUserAccountPasswordError]
            - [`UserAccountPasswordTooLongError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.UserAccountPasswordTooLongError]
            - [`InvalidUserAccountRoleError`][consortium.server.exceptions.service_exceptions.user_accounts_service_exceptions.InvalidUserAccountRoleError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class UserAccountsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the user accounts service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "USER_ACCOUNTS_SERVICE_ERROR"


class UserAccountsDatabaseError(UserAccountsServiceError):
    """Raised when a user accounts database operation fails."""

    code = "USER_ACCOUNTS_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str):
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class UserAccountNotFoundError(UserAccountsServiceError):
    """Base exception raised when the requested user account was not found in the user
    accounts service.
    """

    code = "USER_ACCOUNT_NOT_FOUND_ERROR"


class UserAccountIDNotFoundError(UserAccountNotFoundError):
    """Raised when the requested user account was not found by user account ID in the
    user accounts service.
    """

    code = "USER_ACCOUNT_ID_NOT_FOUND_ERROR"

    def __init__(
        self,
        user_account_id: str,
    ):
        super().__init__(
            message=(
                "Failed to find the requested user account. No user account could "
                f"be found with the provided user account ID '{user_account_id}'."
            ),
            detail={
                "user_account_id": user_account_id,
            },
        )


class UserAccountUsernameNotFoundError(UserAccountNotFoundError):
    """Raised when the requested user account was not found by username in the user
    accounts service.
    """

    code = "USER_ACCOUNT_USERNAME_NOT_FOUND_ERROR"

    def __init__(
        self,
        username: str,
    ):
        super().__init__(
            message=(
                "Failed to find the requested user account. No user account could "
                f"be found with the provided username '{username}'."
            ),
            detail={
                "username": username,
            },
        )


class UserAccountAuthenticationError(UserAccountsServiceError):
    """Raised when a user account fails to authenticate due to invalid credentials."""

    code = "USER_ACCOUNT_AUTHENTICATION_ERROR"

    def __init__(self):
        super().__init__(
            message=(
                "Failed to authenticate the user account. Invalid credentials were "
                "provided."
            ),
        )


class UserAccountManagementError(UserAccountsServiceError):
    """Base exception for all errors that occur during user account creation or
    modification operations.
    """

    code = "USER_ACCOUNT_MANAGEMENT_ERROR"


class UserAccountUsernameAlreadyExistsError(UserAccountManagementError):
    """Raised when attempting to create or modify a user account with a username that is
    already in use by another user account.
    """

    code = "USER_ACCOUNT_USERNAME_ALREADY_EXISTS_ERROR"

    @classmethod
    def _during_user_account_creation(
        cls,
        username: str,
    ) -> UserAccountUsernameAlreadyExistsError:
        return cls(
            message=(
                f"Failed to create the user account. The username '{username}' is "
                f"already in use by another user account."
            ),
        )

    @classmethod
    def _during_user_account_modification(
        cls,
        user_account_str: str,
        username: str,
    ) -> UserAccountUsernameAlreadyExistsError:
        return cls(
            message=(
                f"Failed to modify the user account '{user_account_str}'. The new "
                f"username '{username}' is already in use by another user account."
            ),
        )


class InvalidUserAccountUsernameError(UserAccountManagementError):
    """Raised when attempting to create or modify a user account with a username that is
    empty, starts or ends with a space, or contains anything but printable ASCII
    characters."""

    code = "INVALID_USER_ACCOUNT_USERNAME_ERROR"

    @classmethod
    def _during_user_account_creation(cls) -> InvalidUserAccountUsernameError:
        return cls(
            message=(
                "Failed to create the user account. The username can only contain "
                "printable ASCII characters, and cannot be empty or start or end with "
                "a space."
            ),
        )

    @classmethod
    def _during_user_account_modification(
        cls,
        user_account_str: str,
    ) -> InvalidUserAccountUsernameError:
        return cls(
            message=(
                f"Failed to modify the user account {user_account_str}. The username "
                f"can only contain printable ASCII characters, and cannot be empty or "
                f"start or end with a space."
            ),
        )


class EmptyUserAccountPasswordError(UserAccountManagementError):
    """Raised when attempting to create or modify a user account with an empty password."""

    code = "EMPTY_USER_ACCOUNT_PASSWORD_ERROR"

    @classmethod
    def _during_user_account_creation(cls) -> EmptyUserAccountPasswordError:
        return cls(
            message=(
                "Failed to create the user account. The provided password "
                "cannot be empty."
            ),
        )

    @classmethod
    def _during_user_account_modification(
        cls,
        user_account_str: str,
    ) -> EmptyUserAccountPasswordError:
        return cls(
            message=(
                f"Failed to modify the user account {user_account_str}. The provided "
                "password cannot be empty."
            ),
        )


class UserAccountPasswordTooLongError(UserAccountManagementError):
    """Raised when attempting to create or modify a user account with a password longer
    than the maximum length.
    """

    code = "USER_ACCOUNT_PASSWORD_TOO_LONG_ERROR"

    @classmethod
    def _during_user_account_creation(
        cls, max_length: int
    ) -> UserAccountPasswordTooLongError:
        return cls(
            message=(
                "Failed to create the user account. The provided password is longer "
                f"than the maximum of {max_length} characters."
            ),
            detail={"max_length": max_length},
        )

    @classmethod
    def _during_user_account_modification(
        cls,
        user_account_str: str,
        max_length: int,
    ) -> UserAccountPasswordTooLongError:
        return cls(
            message=(
                f"Failed to modify the user account {user_account_str}. The provided "
                f"password is longer than the maximum of {max_length} characters."
            ),
            detail={"max_length": max_length},
        )


class InvalidUserAccountRoleError(UserAccountManagementError):
    """Raised when attempting to create or modify a user account with a role ID that no
    role has.
    """

    code = "INVALID_USER_ACCOUNT_ROLE_ERROR"

    @classmethod
    def _during_user_account_creation(cls, role_id: str) -> InvalidUserAccountRoleError:
        return cls(
            message=(
                f"Failed to create the user account. No role has the ID '{role_id}'."
            ),
            detail={"role_id": role_id},
        )

    @classmethod
    def _during_user_account_modification(
        cls,
        user_account_str: str,
        role_id: str,
    ) -> InvalidUserAccountRoleError:
        return cls(
            message=(
                f"Failed to modify the user account {user_account_str}. No role has "
                f"the ID '{role_id}'."
            ),
            detail={"role_id": role_id},
        )
