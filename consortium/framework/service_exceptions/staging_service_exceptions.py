"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`StagingServiceError`][consortium.framework.service_exceptions.staging_service_exceptions.StagingServiceError]
        - [`StagingDatabaseError`][consortium.framework.service_exceptions.staging_service_exceptions.StagingDatabaseError]
        - [`StageNotFoundError`][consortium.framework.service_exceptions.staging_service_exceptions.StageNotFoundError]
        - [`DuplicateStageKeyError`][consortium.framework.service_exceptions.staging_service_exceptions.DuplicateStageKeyError]
        - [`InvalidStageKeyError`][consortium.framework.service_exceptions.staging_service_exceptions.InvalidStageKeyError]
        - [`InvalidStageMaxDownloadsError`][consortium.framework.service_exceptions.staging_service_exceptions.InvalidStageMaxDownloadsError]
        - [`InvalidStageAllowedListenersError`][consortium.framework.service_exceptions.staging_service_exceptions.InvalidStageAllowedListenersError]
        - [`InvalidStageDataError`][consortium.framework.service_exceptions.staging_service_exceptions.InvalidStageDataError]
        - [`StageDisabledError`][consortium.framework.service_exceptions.staging_service_exceptions.StageDisabledError]
        - [`StageExhaustedError`][consortium.framework.service_exceptions.staging_service_exceptions.StageExhaustedError]
        - [`StageListenerNotAllowedError`][consortium.framework.service_exceptions.staging_service_exceptions.StageListenerNotAllowedError]
        - [`StageResourceMissingError`][consortium.framework.service_exceptions.staging_service_exceptions.StageResourceMissingError]
"""

import uuid

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class StagingServiceError(BaseServiceError):
    """Base exception for all errors that occur within the staging service."""

    code = "STAGING_SERVICE_ERROR"


class StagingDatabaseError(StagingServiceError):
    """Raised when a staging database operation fails."""

    code = "STAGING_DATABASE_ERROR"

    def __init__(self, operation: str, underlying_error: str) -> None:
        super().__init__(
            message=f"Failed to {operation}. {underlying_error}",
            detail={
                "operation": operation,
                "underlying_error": underlying_error,
            },
        )


class StageNotFoundError(StagingServiceError):
    """Raised when no stage matches the requested stage ID or key."""

    code = "STAGE_NOT_FOUND_ERROR"

    def __init__(self, identifier: str | uuid.UUID) -> None:
        super().__init__(
            message=(
                "Failed to find the requested stage. No stage was found with the "
                f"provided identifier '{identifier}'."
            ),
        )


class DuplicateStageKeyError(StagingServiceError):
    """Raised when a stage key is already assigned to another stage."""

    code = "DUPLICATE_STAGE_KEY_ERROR"

    def __init__(self, key: str) -> None:
        super().__init__(
            message=(
                f"Failed to assign stage key '{key}'. Another stage already uses "
                "this key."
            ),
        )


class InvalidStageKeyError(StagingServiceError):
    """Raised when a stage key fails validation."""

    code = "INVALID_STAGE_KEY_ERROR"

    def __init__(self, key: str, reason: str) -> None:
        super().__init__(
            message=f"Invalid stage key '{key}': {reason}",
        )


class InvalidStageMaxDownloadsError(StagingServiceError):
    """Raised when `max_downloads` is not a positive integer of at most 2147483647."""

    code = "INVALID_STAGE_MAX_DOWNLOADS_ERROR"

    def __init__(self, max_downloads: object) -> None:
        super().__init__(
            message=(
                f"Invalid stage max_downloads '{max_downloads}'. When provided, "
                "max_downloads must be a positive integer of at most 2147483647."
            ),
        )


class InvalidStageAllowedListenersError(StagingServiceError):
    """Raised when `allowed_listener_ids` is provided as an empty collection."""

    code = "INVALID_STAGE_ALLOWED_LISTENERS_ERROR"

    def __init__(self) -> None:
        super().__init__(
            message=(
                "Invalid stage allowed_listener_ids. Provide at least one listener "
                "ID, or omit/set to None to allow any listener."
            ),
        )


class InvalidStageDataError(StagingServiceError):
    """Raised when stage fields or metadata cannot be encoded as JSON/UTF-8."""

    code = "INVALID_STAGE_DATA_ERROR"

    def __init__(self, field_name: str) -> None:
        super().__init__(
            message=(
                f"Invalid stage field '{field_name}'. Value must be valid JSON "
                "encodable as UTF-8."
            ),
        )


class StageDisabledError(StagingServiceError):
    """Raised when consuming a stage that is currently disabled."""

    code = "STAGE_DISABLED_ERROR"

    def __init__(self, stage_id: str | uuid.UUID) -> None:
        super().__init__(
            message=f"Stage '{stage_id}' is currently disabled and cannot be served.",
        )


class StageExhaustedError(StagingServiceError):
    """Raised when consuming a stage that has reached its `max_downloads` limit."""

    code = "STAGE_EXHAUSTED_ERROR"

    def __init__(self, stage_id: str | uuid.UUID, max_downloads: int) -> None:
        super().__init__(
            message=(
                f"Stage '{stage_id}' is exhausted after reaching its maximum of "
                f"{max_downloads} download(s)."
            ),
        )


class StageListenerNotAllowedError(StagingServiceError):
    """Raised when a listener attempts to consume a stage it is not allowed to serve."""

    code = "STAGE_LISTENER_NOT_ALLOWED_ERROR"

    def __init__(
        self,
        stage_id: str | uuid.UUID,
        listener_id: str | uuid.UUID | None,
    ) -> None:
        super().__init__(
            message=(
                f"Listener '{listener_id}' is not allowed to serve stage '{stage_id}'."
            ),
        )


class StageResourceMissingError(StagingServiceError):
    """Raised when a stage's backing payload or asset no longer exists or is missing on disk."""

    code = "STAGE_RESOURCE_MISSING_ERROR"

    def __init__(
        self,
        stage_id: str | uuid.UUID,
        source_type: str,
        resource_id: str | uuid.UUID,
    ) -> None:
        super().__init__(
            message=(
                f"Stage '{stage_id}' cannot be served because its backing "
                f"{source_type} resource '{resource_id}' is missing."
            ),
        )
