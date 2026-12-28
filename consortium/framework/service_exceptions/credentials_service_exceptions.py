"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`CredentialsServiceError`][consortium.framework.service_exceptions.credentials_service_exceptions.CredentialsServiceError]
        - [`CredentialsDatabaseError`][consortium.framework.service_exceptions.credentials_service_exceptions.CredentialsDatabaseError]
        - [`CredentialNotFoundError`][consortium.framework.service_exceptions.credentials_service_exceptions.CredentialNotFoundError]
        - [`EmptyCredentialSecretError`][consortium.framework.service_exceptions.credentials_service_exceptions.EmptyCredentialSecretError]
        - [`InvalidCredentialFieldError`][consortium.framework.service_exceptions.credentials_service_exceptions.InvalidCredentialFieldError]
"""

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class CredentialsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the credentials service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "CREDENTIALS_SERVICE_ERROR"


class CredentialsDatabaseError(CredentialsServiceError):
    """Raised when a credentials database operation fails."""

    code = "CREDENTIALS_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str) -> None:
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class CredentialNotFoundError(CredentialsServiceError):
    """Raised when the requested credential was not found."""

    code = "CREDENTIAL_NOT_FOUND_ERROR"

    def __init__(self, credential_id: str) -> None:
        super().__init__(
            message=(
                "Failed to find the requested credential. No credential was found "
                f"with the provided credential ID '{credential_id}'."
            ),
            detail={"credential_id": credential_id},
        )


class EmptyCredentialSecretError(CredentialsServiceError):
    """Raised when a credential is ingested with an empty secret."""

    code = "EMPTY_CREDENTIAL_SECRET_ERROR"

    def __init__(self) -> None:
        super().__init__(
            message="Failed to ingest the credential. Its secret cannot be empty.",
        )


class InvalidCredentialFieldError(CredentialsServiceError):
    """Raised when a credential field fails validation.

    Covers an invalid secret (a non-string value, or one carrying a NUL byte or a
    character that cannot be encoded as UTF-8), an oversized or control-character
    `realm`, `username`, `host`, `origin` or tag, a malformed `task_id`/`artifact_id`
    UUID supplied on a write, an invalid `CredentialType` or `CredentialStatus`, or an
    invalid `limit`/`offset`.
    """

    code = "INVALID_CREDENTIAL_FIELD_ERROR"

    def __init__(self, field_name: str, reason: str) -> None:
        super().__init__(
            message=f"Failed to validate the credential. The '{field_name}' {reason}.",
            detail={"field": field_name},
        )
