"""
Exception hierarchy:

- [`BaseInfrastructureError`][consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception.BaseInfrastructureError]
    - [`BaseConfigLoadError`][consortium.server.exceptions.infrastructure_exceptions.config_exceptions.BaseConfigLoadError]
        - [`ServerConfigLoadError`][consortium.server.exceptions.infrastructure_exceptions.config_exceptions.ServerConfigLoadError]
        - [`LoggingConfigLoadError`][consortium.server.exceptions.infrastructure_exceptions.config_exceptions.LoggingConfigLoadError]
"""

from typing import ClassVar

from consortium.server.exceptions.infrastructure_exceptions.base_infrastructure_exception import (
    BaseInfrastructureError,
)


class BaseConfigLoadError(BaseInfrastructureError):
    """Base exception for errors reading or validating server configuration files."""

    code: ClassVar[str] = "BASE_CONFIG_LOAD_ERROR"


class ServerConfigLoadError(BaseConfigLoadError):
    """Raised when the server configuration cannot be read or validated."""

    code: ClassVar[str] = "SERVER_CONFIG_LOAD_ERROR"


class LoggingConfigLoadError(BaseConfigLoadError):
    """Raised when the logging configuration cannot be read or validated."""

    code: ClassVar[str] = "LOGGING_CONFIG_LOAD_ERROR"
