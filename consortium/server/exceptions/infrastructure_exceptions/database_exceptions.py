"""
Exception hierarchy:

- [`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]
    - [`BaseDatabaseError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.BaseDatabaseError]
        - [`DatabaseIntegrityError`][consortium.server.exceptions.infrastructure_exceptions.database_exceptions.DatabaseIntegrityError]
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
