"""
Exception hierarchy:

- [`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]
"""

from typing import ClassVar

from pydantic import JsonValue


class BaseInfrastructureError(Exception):
    """Base exception for errors raised by the server's infrastructure.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional JSON-serializable, structured, machine-readable context about
            the error, or None when there is no such context.
    """

    code: ClassVar[str] = "BASE_INFRASTRUCTURE_ERROR"

    def __init__(self, message: str = "", detail: dict[str, JsonValue] | None = None):
        self.message: str = message
        self.detail: dict[str, JsonValue] | None = detail
        super().__init__(message)
