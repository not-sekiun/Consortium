"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`DatabaseServiceError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.DatabaseServiceError]
        - [`DatabaseNotStartedError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.DatabaseNotStartedError]
        - [`DatabaseOperationError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.DatabaseOperationError]
        - [`IncompatibleDatabaseSchemaError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.IncompatibleDatabaseSchemaError]
        - [`PersistentDatabaseUnavailableError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.PersistentDatabaseUnavailableError]
        - [`ExtensionStoreError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.ExtensionStoreError]
            - [`ExtensionStoreInvalidIdentifierError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.ExtensionStoreInvalidIdentifierError]
            - [`ExtensionStoreValueNotSerializableError`][consortium.server.exceptions.service_exceptions.database_service_exceptions.ExtensionStoreValueNotSerializableError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class DatabaseServiceError(BaseServiceError):
    """Base exception for all errors that occur within the database service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "DATABASE_SERVICE_ERROR"


class DatabaseNotStartedError(DatabaseServiceError):
    """Raised when the database is accessed before the database service has been
    started, or after it has been stopped.
    """

    code = "DATABASE_NOT_STARTED_ERROR"


class DatabaseOperationError(DatabaseServiceError):
    """Raised when a database operation fails for a reason other than invalid input.

    The underlying database error is available as the `__cause__` of this exception.
    """

    code = "DATABASE_OPERATION_ERROR"


class IncompatibleDatabaseSchemaError(DatabaseServiceError):
    """Raised when an existing database was created by an earlier, unsupported version.

    The server and the CLI never fall back to an in-memory database for this error, so
    an old database is never silently ignored or used.
    """

    code = "INCOMPATIBLE_DATABASE_SCHEMA_ERROR"


class PersistentDatabaseUnavailableError(DatabaseServiceError):
    """Raised when a persistent database is required but cannot be used.

    This happens when the database is opened without allowing the in-memory fallback
    and no database is configured, the configured database is an in-memory one, or the
    configured database cannot be reached or set up. The underlying error, if any, is
    available as the `__cause__` of this exception.
    """

    code = "PERSISTENT_DATABASE_UNAVAILABLE_ERROR"


class ExtensionStoreError(DatabaseServiceError):
    """Base exception for errors caused by invalid use of the extension store."""

    code = "EXTENSION_STORE_ERROR"


class ExtensionStoreInvalidIdentifierError(ExtensionStoreError):
    """Raised when an extension store namespace, collection, or key is empty, is not a
    string, or exceeds the maximum permitted length.
    """

    code = "EXTENSION_STORE_INVALID_IDENTIFIER_ERROR"


class ExtensionStoreValueNotSerializableError(ExtensionStoreError):
    """Raised when a value written to the extension store cannot be represented as
    standard JSON.
    """

    code = "EXTENSION_STORE_VALUE_NOT_SERIALIZABLE_ERROR"
