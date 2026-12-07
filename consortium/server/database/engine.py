import uuid
from typing import Any

from loguru import logger
from pydantic import ValidationError
from sqlalchemy import event, insert, inspect
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from consortium.server.database.database_models import Base, RoleDBModel
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.role_objects import DEFAULT_ROLES
from consortium.server.utils import format_validation_error

_logger = logger.bind(
    logger_name="Database",
    logger_type=LoggerType.SERVER_LOGGER,
)


def _format_sanitized_error(exc: Exception) -> str:
    # SQLAlchemy `StatementError` strings include bound SQL parameters (such as
    # plaintext passwords in INSERTs), and Pydantic `ValidationError` strings include
    # raw input dicts. Format both without parameter/input payloads so logs never leak
    # credentials regardless of `log_secrets`.
    if isinstance(exc, StatementError):
        if exc.orig is not None:
            return f"{type(exc).__name__}: {exc.orig}"
        return type(exc).__name__
    if isinstance(exc, ValidationError):
        return f"{type(exc).__name__}: {format_validation_error(exc=exc)}"
    return f"{type(exc).__name__}: {exc}"


def _enable_sqlite_foreign_keys(dbapi_connection: Any, connection_record: Any) -> None:
    # SQLite only enforces foreign keys on connections that turn them on.
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_engine(connection_string: str, **kwargs: Any) -> AsyncEngine:
    engine = create_async_engine(connection_string, **kwargs)
    if engine.dialect.name == "sqlite":
        event.listen(engine.sync_engine, "connect", _enable_sqlite_foreign_keys)
    return engine


def _create_in_memory_engine() -> AsyncEngine:
    # A single-slot queue pool keeps the `:memory:` SQLite connection alive across
    # checkouts while serializing concurrent sessions so overlapping transactions never
    # share one connection and clobber each other's commits or rollbacks.
    return create_engine(
        "sqlite+aiosqlite:///:memory:",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
        connect_args={"check_same_thread": False},
    )


def _get_engine(connection_string: str | None = None) -> AsyncEngine:
    if connection_string is None:
        _logger.warning(
            "No database connection string configured. Falling back to an in-memory "
            "aiosqlite database; data will not persist across restarts.",
        )
        return _create_in_memory_engine()

    try:
        if _is_in_memory_sqlite_url(url=make_url(connection_string)):
            _logger.info(
                "Using an in-memory aiosqlite database; data will not persist across "
                "restarts."
            )
            return _create_in_memory_engine()
        return create_engine(connection_string)
    except Exception as exc:
        _logger.warning(
            "Failed to create database engine ({}). Falling back to an in-memory "
            "aiosqlite database; data will not persist across restarts.",
            _format_sanitized_error(exc=exc),
        )
        return _create_in_memory_engine()


def create_session_factory(
    engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, expire_on_commit=False)


async def _populate_database(engine: AsyncEngine) -> None:
    async with engine.begin() as conn:
        if conn.dialect.name == "sqlite":
            # pysqlite autocommits DDL run outside an explicit transaction, which would
            # leave the tables behind after a failed seed and mark the database as
            # initialized without its roles.
            await conn.exec_driver_sql("BEGIN")
        existing_tables = await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names()),
        )
        # The roles table marks a database as already initialized, so roles the
        # operators deleted are never recreated.
        is_new_database = RoleDBModel.__tablename__ not in existing_tables
        await conn.run_sync(Base.metadata.create_all)
        if is_new_database:
            await conn.execute(
                insert(RoleDBModel),
                [
                    {
                        "role_id": uuid.uuid4(),
                        "name": role.name,
                        "description": role.description,
                        "permissions": sorted(role.permissions),
                    }
                    for role in DEFAULT_ROLES
                ],
            )
    if is_new_database:
        _logger.info(
            "Initialized new database with {} default role(s) and no user accounts. "
            "Create the first account with `consortium account create`.",
            len(DEFAULT_ROLES),
        )


def _is_in_memory_sqlite_url(url: URL) -> bool:
    # SQLite treats an empty database path as `:memory:`.
    return url.drivername == "sqlite+aiosqlite" and url.database in (
        None,
        "",
        ":memory:",
    )


def _is_in_memory_sqlite(engine: AsyncEngine) -> bool:
    return _is_in_memory_sqlite_url(url=engine.url)


async def _initialize_persistent_database(
    connection_string: str | None,
) -> AsyncEngine:
    if connection_string is None:
        raise PersistentDatabaseUnavailableError(
            "No database is configured. Set `database` in the server configuration "
            "file or the CONSORTIUM_DATABASE_URL environment variable to a persistent "
            "database connection string."
        )
    try:
        engine = create_engine(connection_string)
    except Exception as exc:
        raise PersistentDatabaseUnavailableError(
            "Failed to create the database engine from the configured connection "
            f"string ({_format_sanitized_error(exc=exc)})."
        ) from exc
    if _is_in_memory_sqlite(engine=engine):
        await engine.dispose()
        raise PersistentDatabaseUnavailableError(
            "The configured database is an in-memory database. Changes would be "
            "discarded when the command exits; configure a persistent database."
        )
    try:
        await _populate_database(engine=engine)
        return engine
    except Exception as exc:
        await engine.dispose()
        raise PersistentDatabaseUnavailableError(
            f"Failed to set up the database at '{engine.url}' "
            f"({_format_sanitized_error(exc=exc)})."
        ) from exc
    except BaseException:
        await engine.dispose()
        raise


async def initialize_database(
    connection_string: str | None,
    allow_in_memory_fallback: bool = True,
) -> AsyncEngine:
    """Creates the engine and the tables, seeding the default roles into a new database.

    A new database has no user accounts.

    Args:
        connection_string: The SQLAlchemy async connection string, or None.
        allow_in_memory_fallback: When True, a missing or unusable database falls back
            to an in-memory aiosqlite database (the server's behavior). When False, a
            persistent database is required and failures are raised instead, so
            callers such as the CLI never report success for discarded changes.

    Raises:
        PersistentDatabaseUnavailableError: If `allow_in_memory_fallback` is False and
            no persistent database is configured or it cannot be set up.
    """
    if not allow_in_memory_fallback:
        return await _initialize_persistent_database(
            connection_string=connection_string,
        )
    engine = _get_engine(connection_string=connection_string)
    using_in_memory = _is_in_memory_sqlite(engine=engine)
    try:
        await _populate_database(engine=engine)
        return engine
    except Exception as exc:
        await engine.dispose()
        if using_in_memory:
            raise
        _logger.warning(
            "Failed to set up database at '{}' ({}). Falling back to an in-memory "
            "aiosqlite database; data will not persist across restarts.",
            engine.url,
            _format_sanitized_error(exc=exc),
        )
    except BaseException:
        await engine.dispose()
        raise

    fallback_engine = _create_in_memory_engine()
    try:
        await _populate_database(engine=fallback_engine)
        return fallback_engine
    except BaseException:
        await fallback_engine.dispose()
        raise
