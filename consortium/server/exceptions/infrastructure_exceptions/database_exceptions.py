"""
Exception hierarchy:

- [`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]
    - [`BaseDatabaseError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.BaseDatabaseError]
        - [`DatabaseIntegrityError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.DatabaseIntegrityError]
        - [`DatabaseReferenceNotFoundError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.DatabaseReferenceNotFoundError]
        - [`DatabaseStateError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.DatabaseStateError]
"""

from typing import ClassVar

from consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception import (
    BaseInfrastructureError,
)


class BaseDatabaseError(BaseInfrastructureError):
    """Base exception for errors raised by the server's databases."""

    code: ClassVar[str] = "BASE_DATABASE_ERROR"


class DatabaseIntegrityError(BaseDatabaseError):
    """Raised when a database constraint is violated."""

    code: ClassVar[str] = "DATABASE_INTEGRITY_ERROR"


class DatabaseReferenceNotFoundError(BaseDatabaseError):
    """Raised when a write refers to a row that does not exist."""

    code: ClassVar[str] = "DATABASE_REFERENCE_NOT_FOUND_ERROR"


class DatabaseStateError(BaseDatabaseError):
    """Raised when a write targets a row whose current state forbids the operation."""

    code: ClassVar[str] = "DATABASE_STATE_ERROR"
