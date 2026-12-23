"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AppServiceError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppServiceError]
        - [`AppNotPreparedError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppNotPreparedError]
        - [`AppConfigurationFrozenError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppConfigurationFrozenError]
        - [`AppRegistrationConflictError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppRegistrationConflictError]
        - [`AppInvalidPathError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppInvalidPathError]
        - [`AppLifecycleError`][consortium.server.exceptions.service_exceptions.app_service_exceptions.AppLifecycleError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AppServiceError(BaseServiceError):
    """Base exception for all errors that occur within the app service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "APP_SERVICE_ERROR"


class AppNotPreparedError(AppServiceError):
    """Raised when the HTTP application is accessed or configured before it has been
    prepared for a server run.
    """

    code = "APP_NOT_PREPARED_ERROR"


class AppConfigurationFrozenError(AppServiceError):
    """Raised when an extension attempts to register routes or mounts after HTTP
    configuration has been frozen for serving.
    """

    code = "APP_CONFIGURATION_FROZEN_ERROR"


class AppRegistrationConflictError(AppServiceError):
    """Raised when a route, mount, namespace, or OpenAPI operation ID collides with an
    existing registration on the HTTP application.
    """

    code = "APP_REGISTRATION_CONFLICT_ERROR"


class AppInvalidPathError(AppServiceError):
    """Raised when a router prefix or mount path is malformed or targets a reserved
    framework namespace.
    """

    code = "APP_INVALID_PATH_ERROR"


class AppLifecycleError(AppServiceError):
    """Raised when the HTTP runtime fails to bind, start, or execute a registered
    mounted application lifespan.
    """

    code = "APP_LIFECYCLE_ERROR"
