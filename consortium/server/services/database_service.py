from typing import Any

from loguru import logger
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
    is_in_memory_sqlite_url,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    DatabaseNotStartedError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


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


class DatabaseService:
    """Owns the server's database lifecycle.

    The database is created and seeded by `start` and released by `stop`, which the
    server calls during its startup and shutdown procedures. Stores built on the
    database, such as the extension store, live in their own services and use
    `session_factory`.
    """

    def __init__(
        self,
        server_config_service: ServerConfigService,
        show_query_values: bool,
    ) -> None:
        self._server_config_service = server_config_service
        self._show_query_values = show_query_values
        self._engine: AsyncEngine | None = None
        self._session_factory_handle = _SessionFactoryHandle()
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
    def is_in_memory(self) -> bool:
        """Whether the database is an in-memory database, discarded when it stops.

        Raises:
            DatabaseNotStartedError: If the service has not been started.
        """
        return is_in_memory_sqlite_url(url=self.engine.url)

    @property
    def session_factory(self) -> Any:
        """A session factory for server internal databases, usable once started."""
        return self._session_factory_handle

    @property
    def engine(self) -> AsyncEngine:
        """The underlying SQLAlchemy engine.

        This is an unmanaged escape hatch for advanced use. The extension store is the
        supported way for extensions to persist data. Anything created directly through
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
    async def start(self, require_persistent: bool = False) -> None:
        """Creates the database engine and tables, seeding a new database's roles.

        Does nothing if the service is already started.

        Args:
            require_persistent: Whether to refuse an in-memory database, which is what
                the server uses when no database is configured.

        Raises:
            PersistentDatabaseUnavailableError: If the configured database cannot be
                set up, or `require_persistent` is True and the database is in memory.
            IncompatibleDatabaseSchemaError: If the database was created by an earlier,
                unsupported version.
        """
        if self._engine is not None:
            return
        self._engine = await initialize_database(
            connection_string=self._server_config_service.server_config.database.url,
            require_persistent=require_persistent,
            show_query_values=self._show_query_values,
        )
        self._session_factory_handle.bind(create_session_factory(engine=self._engine))

    @log_and_propagate_error_on_service_method
    async def stop(self) -> None:
        """Releases the database engine. Does nothing if the service is not started."""
        engine, self._engine = self._engine, None
        self._session_factory_handle.unbind()
        if engine is not None:
            await engine.dispose()
