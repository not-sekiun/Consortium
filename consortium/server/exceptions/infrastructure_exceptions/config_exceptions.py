"""
Exception hierarchy:

- [`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]
    - [`ServerConfigLoadError`][consortium.server.exceptions.infrastructure_exceptions.config_exceptions.ServerConfigLoadError]
"""

from typing import ClassVar

from consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception import (
    BaseInfrastructureError,
)


class ServerConfigLoadError(BaseInfrastructureError):
    """Raised when the server configuration cannot be read or validated."""

    code: ClassVar[str] = "SERVER_CONFIG_LOAD_ERROR"
