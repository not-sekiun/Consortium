"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`InvalidPageError`][consortium.framework.service_exceptions.collection_service_exceptions.InvalidPageError]
"""

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class InvalidPageError(BaseServiceError):
    """Raised when the `limit` or `offset` of a list is below its minimum."""

    code = "INVALID_PAGE_ERROR"

    def __init__(self, parameter: str, minimum: int) -> None:
        super().__init__(
            message=(
                f"Failed to list the requested page. '{parameter}' must be at least "
                f"{minimum}."
            ),
            detail={"parameter": parameter, "minimum": minimum},
        )
