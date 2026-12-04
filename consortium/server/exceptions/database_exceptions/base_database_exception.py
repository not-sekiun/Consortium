from typing import ClassVar

from pydantic import JsonValue


class BaseDatabaseError(Exception):
    """Base exception for errors raised by the server's databases.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong.
        detail: Optional JSON-serializable context about the error.
    """

    code: ClassVar[str] = "BASE_DATABASE_ERROR"

    def __init__(
        self, message: str = "", detail: dict[str, JsonValue] | None = None
    ) -> None:
        self.message: str = message
        self.detail: dict[str, JsonValue] | None = detail
        super().__init__(message)


class DatabaseIntegrityError(BaseDatabaseError):
    """Raised when a database constraint is violated."""

    code: ClassVar[str] = "DATABASE_INTEGRITY_ERROR"
