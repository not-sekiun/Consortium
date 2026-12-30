"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`EncryptionServiceError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionServiceError]
        - [`EncryptionDatabaseError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionDatabaseError]
        - [`EncryptionKeyNotFoundError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionKeyNotFoundError]
        - [`EncryptionKeyNameAlreadyExistsError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionKeyNameAlreadyExistsError]
        - [`InvalidEncryptionKeyNameError`][consortium.framework.service_exceptions.encryption_service_exceptions.InvalidEncryptionKeyNameError]
        - [`InvalidEncryptionMetadataError`][consortium.framework.service_exceptions.encryption_service_exceptions.InvalidEncryptionMetadataError]
        - [`InvalidEncryptionKeyMaterialError`][consortium.framework.service_exceptions.encryption_service_exceptions.InvalidEncryptionKeyMaterialError]
        - [`EncryptionKeyInUseError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionKeyInUseError]
        - [`EncryptionKeyAlgorithmMismatchError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionKeyAlgorithmMismatchError]
        - [`EncryptionProfileNotFoundError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionProfileNotFoundError]
        - [`EncryptionProfileNameAlreadyExistsError`][consortium.framework.service_exceptions.encryption_service_exceptions.EncryptionProfileNameAlreadyExistsError]
        - [`InvalidEncryptionProfileNameError`][consortium.framework.service_exceptions.encryption_service_exceptions.InvalidEncryptionProfileNameError]
"""

from pydantic import JsonValue

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class EncryptionServiceError(BaseServiceError):
    """Base exception for all errors raised by the encryption service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "ENCRYPTION_SERVICE_ERROR"


class EncryptionDatabaseError(EncryptionServiceError):
    """Raised when an encryption database operation fails."""

    code = "ENCRYPTION_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str):
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class EncryptionKeyNotFoundError(EncryptionServiceError):
    """Raised when no managed key has the requested key ID or name."""

    code = "ENCRYPTION_KEY_NOT_FOUND_ERROR"

    def __init__(self, identifier: str):
        super().__init__(
            message=(
                "Failed to find the requested encryption key. No key was found for "
                f"'{identifier}'."
            ),
            detail={"identifier": identifier},
        )


class EncryptionKeyNameAlreadyExistsError(EncryptionServiceError):
    """Raised when a key is created or renamed to a name another key already holds."""

    code = "ENCRYPTION_KEY_NAME_ALREADY_EXISTS_ERROR"

    def __init__(self, name: str):
        super().__init__(
            message=(
                f"Failed to store the encryption key. The name '{name}' is already in "
                "use by another key."
            ),
            detail={"name": name},
        )


class InvalidEncryptionKeyNameError(EncryptionServiceError):
    """Raised when a key name is empty, too long, padded, holds a control character, or
    parses as a UUID.
    """

    code = "INVALID_ENCRYPTION_KEY_NAME_ERROR"

    def __init__(self, name: str, max_length: int):
        super().__init__(
            message=(
                "Failed to store the encryption key. The name must be a non-empty "
                f"string of at most {max_length} characters, without leading or "
                "trailing whitespace or control characters, and must not be a UUID."
            ),
            detail={"name": name, "max_length": max_length},
        )


class InvalidEncryptionMetadataError(EncryptionServiceError):
    """Raised when the description or the free-form metadata of a key or profile cannot
    be stored, such as text that UTF-8 cannot encode, a value that is not JSON or
    metadata nested more than 64 levels deep.
    """

    code = "INVALID_ENCRYPTION_METADATA_ERROR"

    def __init__(self, field_name: str):
        super().__init__(
            message=(
                f"Invalid encryption field '{field_name}'. The value must be valid "
                "JSON encodable as UTF-8 and nested at most 64 levels deep, and a "
                "description must not contain a NUL character."
            ),
            detail={"field_name": field_name},
        )


class InvalidEncryptionKeyMaterialError(EncryptionServiceError):
    """Raised when imported key material does not match its declared algorithm."""

    code = "INVALID_ENCRYPTION_KEY_MATERIAL_ERROR"

    def __init__(self, message: str):
        super().__init__(message=f"Invalid encryption key material. {message}")


class EncryptionKeyInUseError(EncryptionServiceError):
    """Raised when deleting a key that one or more profiles still reference."""

    code = "ENCRYPTION_KEY_IN_USE_ERROR"

    def __init__(self, identifier: str):
        super().__init__(
            message=(
                f"Failed to delete the encryption key '{identifier}'. It is still "
                "referenced by one or more encryption profiles. Update or delete those "
                "profiles first."
            ),
            detail={"identifier": identifier},
        )


class EncryptionKeyAlgorithmMismatchError(EncryptionServiceError):
    """Raised when a key's algorithm does not allow the requested operation or does not
    match the algorithm a pipeline step requires.
    """

    code = "ENCRYPTION_KEY_ALGORITHM_MISMATCH_ERROR"

    def __init__(self, message: str, detail: dict[str, JsonValue] | None = None):
        super().__init__(message=message, detail=detail)


class EncryptionProfileNotFoundError(EncryptionServiceError):
    """Raised when no profile has the requested profile ID or name."""

    code = "ENCRYPTION_PROFILE_NOT_FOUND_ERROR"

    def __init__(self, identifier: str):
        super().__init__(
            message=(
                "Failed to find the requested encryption profile. No profile was found "
                f"for '{identifier}'."
            ),
            detail={"identifier": identifier},
        )


class EncryptionProfileNameAlreadyExistsError(EncryptionServiceError):
    """Raised when a profile is created or renamed to a name another profile holds."""

    code = "ENCRYPTION_PROFILE_NAME_ALREADY_EXISTS_ERROR"

    def __init__(self, name: str):
        super().__init__(
            message=(
                f"Failed to store the encryption profile. The name '{name}' is already "
                "in use by another profile."
            ),
            detail={"name": name},
        )


class InvalidEncryptionProfileNameError(EncryptionServiceError):
    """Raised when a profile name is empty, too long, padded, holds a control
    character, or parses as a UUID.
    """

    code = "INVALID_ENCRYPTION_PROFILE_NAME_ERROR"

    def __init__(self, name: str, max_length: int):
        super().__init__(
            message=(
                "Failed to store the encryption profile. The name must be a non-empty "
                f"string of at most {max_length} characters, without leading or "
                "trailing whitespace or control characters, and must not be a UUID."
            ),
            detail={"name": name, "max_length": max_length},
        )
