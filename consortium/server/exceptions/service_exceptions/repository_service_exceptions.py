"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`RepositoryServiceError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.RepositoryServiceError]
        - [`ResourceNotFoundError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.ResourceNotFoundError]
        - [`ResourceAlreadyExistsError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.ResourceAlreadyExistsError]
        - [`ResourceIDReservationNotFoundError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.ResourceIDReservationNotFoundError]
        - [`RepositoryResourceDataSchemaError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.RepositoryResourceDataSchemaError]
        - [`RepositoryDatabaseError`][consortium.server.exceptions.service_exceptions.repository_service_exceptions.RepositoryDatabaseError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)
from consortium.server.models.repository_models import RepositoryName


class RepositoryServiceError(BaseServiceError):
    """Base exception for all errors that occur within the repository service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "REPOSITORY_SERVICE_ERROR"


class ResourceNotFoundError(RepositoryServiceError):
    """Raised when the requested resource was not found in the repository service."""

    code = "RESOURCE_NOT_FOUND_ERROR"

    def __init__(self, resource_id: str):
        super().__init__(
            message=(
                "Failed to find the requested resource. No resource was found with the "
                f"provided resource ID '{resource_id}'."
            ),
            detail={"resource_id": resource_id},
        )


class ResourceAlreadyExistsError(RepositoryServiceError):
    """Raised when a resource with the provided resource ID already exists in the
    repository service.
    """

    code = "RESOURCE_ALREADY_EXISTS_ERROR"

    def __init__(self, resource_id: str):
        super().__init__(
            message=(
                "Failed to perform the requested operation on the resource. The "
                f"resource with the provided resource ID '{resource_id}' already "
                "exists."
            ),
            detail={"resource_id": resource_id},
        )


class ResourceIDReservationNotFoundError(RepositoryServiceError):
    """Raised when a resource ID passed to create_file or create_directory has no
    matching reservation.
    """

    code = "RESOURCE_ID_RESERVATION_NOT_FOUND_ERROR"

    def __init__(self, resource_id: str):
        super().__init__(
            message=(
                f"Failed to create the repository resource and assign it the provided "
                f"resource ID. No reservation was found for the provided resource ID "
                f"'{resource_id}'. Reserve a resource ID first using "
                f"`RepositoryService.reserve_resource_id` before creating a resource "
                f"with that ID."
            ),
            detail={"resource_id": resource_id},
        )


class RepositoryResourceDataSchemaError(RepositoryServiceError):
    """Raised when the persisted `data` field of a repository resource fails
    validation against the repository's configured `data_model` on load.
    """

    code = "REPOSITORY_RESOURCE_DATA_SCHEMA_ERROR"

    def __init__(
        self,
        repository: RepositoryName,
        resource_id: str,
        validation_error_message: str,
    ):
        super().__init__(
            message=(
                f"Failed to load repository metadata for '{repository}'. The `data` "
                f"field of the repository resource with resource ID '{resource_id}' "
                f"failed validation. {validation_error_message}"
            ),
            detail={
                "repository": repository,
                "resource_id": resource_id,
                "validation_error_message": validation_error_message,
            },
        )


class RepositoryDatabaseError(RepositoryServiceError):
    """Raised when a repository metadata database operation fails."""

    code = "REPOSITORY_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str):
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )
