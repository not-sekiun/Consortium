import uuid
from typing import Any

from loguru import logger
from pydantic import ValidationError
from sqlalchemy import event, insert, inspect
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from consortium.server.database.database_models import (
    Base,
    RoleDBModel,
    UserAccountDBModel,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    IncompatibleDatabaseSchemaError,
    PersistentDatabaseUnavailableError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.role_objects import DEFAULT_ROLES
from consortium.server.utils.error_utils import format_validation_error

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


_SQLITE_BUSY_TIMEOUT_MS = 5000


def _configure_sqlite_connection(
    dbapi_connection: Any,
    connection_record: Any,
    *,
    enable_wal: bool,
) -> None:
    # SQLite only enforces foreign keys and busy timeouts on connections that turn them
    # on. File-backed databases also use WAL mode so concurrent readers and writers
    # (for example, CLI commands alongside a running server) do not collide with
    # "database is locked".
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
        if enable_wal:
            cursor.execute("PRAGMA journal_mode=WAL")
    finally:
        cursor.close()


def create_engine(connection_string: str, **kwargs: Any) -> AsyncEngine:
    engine = create_async_engine(connection_string, **kwargs)
    if engine.dialect.name == "sqlite":
        enable_wal = not is_in_memory_sqlite_url(url=engine.url)
        event.listen(
            engine.sync_engine,
            "connect",
            lambda dbapi_connection, connection_record: _configure_sqlite_connection(
                dbapi_connection=dbapi_connection,
                connection_record=connection_record,
                enable_wal=enable_wal,
            ),
        )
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
        if is_in_memory_sqlite_url(url=connection_string):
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
        if UserAccountDBModel.__tablename__ in existing_tables:
            account_columns = await conn.run_sync(
                lambda sync_conn: {
                    column["name"]
                    for column in inspect(sync_conn).get_columns(
                        UserAccountDBModel.__tablename__
                    )
                },
            )
            if "password" in account_columns and "password_hash" not in account_columns:
                raise IncompatibleDatabaseSchemaError(
                    "This database was created by an earlier version that stored "
                    "plaintext passwords, and it is not supported. Point the server "
                    "at a new database, or drop the `user_accounts` table and "
                    "recreate the accounts with `consortium account create`."
                )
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
            "Initialized new database with {} default role(s).", len(DEFAULT_ROLES)
        )


def is_in_memory_sqlite_url(url: str | URL) -> bool:
    # SQLite treats an empty database path as `:memory:`. A URL that cannot be parsed
    # names no database at all.
    try:
        parsed = make_url(url)
    except ArgumentError:
        return False
    return parsed.drivername == "sqlite+aiosqlite" and parsed.database in (
        None,
        "",
        ":memory:",
    )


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
    if is_in_memory_sqlite_url(url=engine.url):
        await engine.dispose()
        raise PersistentDatabaseUnavailableError(
            "The configured database is an in-memory database. Changes would be "
            "discarded when the command exits; configure a persistent database."
        )
    try:
        await _populate_database(engine=engine)
        return engine
    except IncompatibleDatabaseSchemaError:
        await engine.dispose()
        raise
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
        IncompatibleDatabaseSchemaError: If the database has the old plaintext
            `password` column. This is raised in both modes, never replaced by a
            fallback.
    """
    if not allow_in_memory_fallback:
        return await _initialize_persistent_database(
            connection_string=connection_string,
        )
    engine = _get_engine(connection_string=connection_string)
    using_in_memory = is_in_memory_sqlite_url(url=engine.url)
    try:
        await _populate_database(engine=engine)
        return engine
    except IncompatibleDatabaseSchemaError:
        # Never fall back to an empty in-memory database: the server would start with no
        # accounts and leave the unusable file on disk.
        await engine.dispose()
        raise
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
