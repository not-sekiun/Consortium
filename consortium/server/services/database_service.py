import json
from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from consortium.server.database.database_models import (
    PLUGIN_STORE_IDENTIFIER_MAX_LENGTH,
)
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
)
from consortium.server.database.plugin_store_database import (
    MISSING,
    PluginStoreDatabase,
)
from consortium.server.exceptions.database_exceptions.base_database_exception import (
    BaseDatabaseError,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    DatabaseNotStartedError,
    DatabaseOperationError,
    PluginStoreInvalidIdentifierError,
    PluginStoreValueNotSerializableError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.authorization_service import AuthorizationService
from consortium.server.services.paths_service import PathsService
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.utils import log_and_propagate_error_on_service_method


class _SessionFactoryHandle:
    """A stable session factory whose underlying database is bound on service start.

    Lets databases that are constructed before the server starts (such as the user
    accounts database) hold a reference that becomes usable once the database service
    has been started, and unusable again once it has been stopped.
    """

    def __init__(self) -> None:
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    def bind(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    def unbind(self) -> None:
        self._session_factory = None

    def _require(self) -> async_sessionmaker[AsyncSession]:
        if self._session_factory is None:
            raise DatabaseNotStartedError(
                "The database has not been started. Start the database service "
                "before accessing the database."
            )
        return self._session_factory

    def __call__(self) -> AsyncSession:
        return self._require()()

    def begin(self):
        return self._require().begin()


def _validate_identifier(name: str, value: object) -> None:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > PLUGIN_STORE_IDENTIFIER_MAX_LENGTH
    ):
        raise PluginStoreInvalidIdentifierError(
            message=(
                f"The plugin store {name} must be a non-empty string of at most "
                f"{PLUGIN_STORE_IDENTIFIER_MAX_LENGTH} characters."
            )
        )


def _validate_value(value: object) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise PluginStoreValueNotSerializableError(
            message=f"The value cannot be stored because it is not valid JSON: {exc}"
        ) from None


class DatabaseService:
    """Owns the server's database and the plugin store built on top of it.

    The database is created and seeded by `start` and released by `stop`, which the
    server calls during its startup and shutdown procedures.

    The plugin store is a shared, persistent store for plugins. Values are JSON and are
    addressed by (namespace, collection, key), much like an IndexedDB object store.
    Each plugin is given its own namespace through its `PluginDatabaseService`, which
    is what plugins should use rather than calling this service directly.
    """

    def __init__(
        self,
        server_config_service: ServerConfigService,
        paths_service: PathsService,
        authorization_service: AuthorizationService,
    ) -> None:
        self._server_config_service = server_config_service
        self._paths_service = paths_service
        self._authorization_service = authorization_service
        self._engine: AsyncEngine | None = None
        self._session_factory_handle = _SessionFactoryHandle()
        self._plugin_store_database = PluginStoreDatabase(
            session_factory=self._session_factory_handle
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Database Service"

    def __repr__(self) -> str:
        return f"DatabaseService(started={self.is_started})"

    @property
    def is_started(self) -> bool:
        return self._engine is not None

    @property
    def session_factory(self) -> Any:
        """A session factory for server internal databases, usable once started."""
        return self._session_factory_handle

    @property
    def engine(self) -> AsyncEngine:
        """The underlying SQLAlchemy engine.

        This is an unmanaged escape hatch for advanced use. The plugin store is the
        supported way for plugins to persist data. Anything created directly through
        the engine is the caller's responsibility to name safely, migrate, and clean
        up, and must not interfere with the server's own tables.

        Raises:
            DatabaseNotStartedError: If the service has not been started.
        """
        if self._engine is None:
            raise DatabaseNotStartedError(
                "The database has not been started. Start the database service "
                "before accessing the database engine."
            )
        return self._engine

    @log_and_propagate_error_on_service_method
    async def start(self) -> None:
        """Creates the database engine, creates tables, and seeds default data.

        Does nothing if the service is already started.
        """
        if self._engine is not None:
            return
        self._engine = await initialize_database(
            connection_string=self._server_config_service.server_config.database,
            default_user_accounts_file=self._paths_service.user_accounts_json_file,
            valid_roles=self._authorization_service.get_all_roles().keys(),
        )
        self._session_factory_handle.bind(create_session_factory(engine=self._engine))

    @log_and_propagate_error_on_service_method
    async def stop(self) -> None:
        """Releases the database engine. Does nothing if the service is not started."""
        engine, self._engine = self._engine, None
        self._session_factory_handle.unbind()
        if engine is not None:
            await engine.dispose()

    async def _run_store_operation(self, operation):
        if self._engine is None:
            operation.close()  # Avoid a "coroutine was never awaited" warning.
            raise DatabaseNotStartedError(
                "The database has not been started. Start the database service "
                "before using the plugin store."
            )
        try:
            return await operation
        except BaseDatabaseError as exc:
            raise DatabaseOperationError(message=exc.message) from exc

    @log_and_propagate_error_on_service_method
    async def plugin_store_get(
        self, namespace: str, collection: str, key: str, default: Any = None
    ) -> Any:
        """Returns the value stored under `key`, or `default` if there is none.

        Raises:
            PluginStoreInvalidIdentifierError: If an identifier is invalid.
            DatabaseNotStartedError: If the service has not been started.
            DatabaseOperationError: If the database operation fails.
        """
        for name, value in (
            ("namespace", namespace),
            ("collection", collection),
            ("key", key),
        ):
            _validate_identifier(name, value)
        value = await self._run_store_operation(
            self._plugin_store_database.get(namespace, collection, key)
        )
        return default if value is MISSING else value

    @log_and_propagate_error_on_service_method
    async def plugin_store_put(
        self, namespace: str, collection: str, key: str, value: Any
    ) -> None:
        """Stores a JSON serializable `value` under `key`, replacing any existing one.

        Raises:
            PluginStoreInvalidIdentifierError: If an identifier is invalid.
            PluginStoreValueNotSerializableError: If `value` is not valid JSON.
            DatabaseNotStartedError: If the service has not been started.
            DatabaseOperationError: If the database operation fails.
        """
        for name, ident in (
            ("namespace", namespace),
            ("collection", collection),
            ("key", key),
        ):
            _validate_identifier(name, ident)
        _validate_value(value)
        await self._run_store_operation(
            self._plugin_store_database.put(namespace, collection, key, value)
        )

    @log_and_propagate_error_on_service_method
    async def plugin_store_delete(
        self, namespace: str, collection: str, key: str
    ) -> bool:
        """Deletes the entry under `key`. Returns whether an entry existed."""
        for name, value in (
            ("namespace", namespace),
            ("collection", collection),
            ("key", key),
        ):
            _validate_identifier(name, value)
        return await self._run_store_operation(
            self._plugin_store_database.delete(namespace, collection, key)
        )

    @log_and_propagate_error_on_service_method
    async def plugin_store_get_all(
        self, namespace: str, collection: str, key_prefix: str | None = None
    ) -> dict[str, Any]:
        """Returns every entry in a collection as a dict ordered by key, optionally
        restricted to keys starting with `key_prefix`.
        """
        _validate_identifier("namespace", namespace)
        _validate_identifier("collection", collection)
        return await self._run_store_operation(
            self._plugin_store_database.get_all(namespace, collection, key_prefix)
        )

    @log_and_propagate_error_on_service_method
    async def plugin_store_list_collections(self, namespace: str) -> list[str]:
        """Returns the names of the namespace's non-empty collections."""
        _validate_identifier("namespace", namespace)
        return await self._run_store_operation(
            self._plugin_store_database.list_collections(namespace)
        )

    @log_and_propagate_error_on_service_method
    async def plugin_store_clear_collection(
        self, namespace: str, collection: str
    ) -> int:
        """Deletes every entry in a collection. Returns the number deleted."""
        _validate_identifier("namespace", namespace)
        _validate_identifier("collection", collection)
        return await self._run_store_operation(
            self._plugin_store_database.clear_collection(namespace, collection)
        )

    @log_and_propagate_error_on_service_method
    async def plugin_store_delete_namespace(self, namespace: str) -> int:
        """Deletes all of a plugin's stored data. Returns the number of entries
        deleted.

        Plugin data otherwise persists across restarts and plugin unloads, so this is
        how a plugin's data is removed permanently.
        """
        _validate_identifier("namespace", namespace)
        return await self._run_store_operation(
            self._plugin_store_database.delete_namespace(namespace)
        )
