import asyncio
import random
import sqlite3
import time
import uuid
from typing import Any

from loguru import logger
from pydantic import ValidationError
from sqlalchemy import Connection, event, insert, inspect, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool
from sqlalchemy.util.concurrency import await_only

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.server.database.database_models import (
    Base,
    RoleDBModel,
)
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
_SQLITE_WAL_RETRY_DEADLINE_S = _SQLITE_BUSY_TIMEOUT_MS / 1000.0
SQLITE_WRITE_TRANSACTION_OPTION = "sqlite_write_transaction"
# Fixed 64-bit advisory lock key ("consorti" in ASCII) that serializes first-time
# schema creation and role seeding across concurrent PostgreSQL startups. Any arbitrary
# number works here.
_POSTGRES_INIT_LOCK_KEY = 0x636F6E736F727469


def _enable_sqlite_wal(cursor: Any) -> None:
    # Switching journal mode from rollback to WAL requires an EXCLUSIVE lock, which
    # returns SQLITE_BUSY immediately (bypassing busy_timeout) when concurrent
    # connections open a fresh database at the same time. Once one connection wins,
    # the WAL mode is persisted in the file header and subsequent retries succeed.
    deadline = time.monotonic() + _SQLITE_WAL_RETRY_DEADLINE_S
    attempt = 0
    while True:
        try:
            cursor.execute("PRAGMA journal_mode=WAL")
            return
        except sqlite3.OperationalError as exc:
            if (
                exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
                or time.monotonic() >= deadline
            ):
                raise
            attempt += 1
            delay = min(0.05, 0.002 * attempt) + random.uniform(0.0, 0.005)
            await_only(asyncio.sleep(delay))


def _lower(text: str | None) -> str | None:
    return None if text is None else text.lower()


def _configure_sqlite_connection(
    dbapi_connection: Any,
    connection_record: Any,
    *,
    enable_wal: bool,
) -> None:
    # Disable pysqlite's implicit transaction management so SQLAlchemy controls every
    # transaction boundary via `_begin_sqlite_transaction` (BEGIN vs BEGIN IMMEDIATE).
    # SQLite also only enforces foreign keys and busy timeouts on connections that turn
    # them on; file-backed databases use WAL mode so concurrent readers and writers
    # (for example, CLI commands alongside a running server) do not collide.
    dbapi_connection.isolation_level = None
    # SQLite's own `lower` only changes the letters A to Z, where PostgreSQL's changes
    # every letter. Searches and sorts that ignore case use it on both.
    dbapi_connection.create_function("lower", 1, _lower, deterministic=True)
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.execute(f"PRAGMA busy_timeout={_SQLITE_BUSY_TIMEOUT_MS}")
        if enable_wal:
            _enable_sqlite_wal(cursor=cursor)
    finally:
        cursor.close()


def _begin_sqlite_transaction(conn: Connection) -> None:
    if conn.get_execution_options().get(SQLITE_WRITE_TRANSACTION_OPTION):
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    else:
        conn.exec_driver_sql("BEGIN")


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
        event.listen(engine.sync_engine, "begin", _begin_sqlite_transaction)
    return engine


def _create_in_memory_engine(show_query_values: bool) -> AsyncEngine:
    # A `:memory:` database belongs to one connection, and SQLAlchemy closes the
    # connection of a query that is cancelled. A named one in SQLite's memdb file system
    # lasts as long as any connection to it, so one is held open until the engine is
    # disposed of.
    uri = f"file:/{uuid.uuid4().hex}?vfs=memdb"
    holder = sqlite3.connect(uri, uri=True, check_same_thread=False)
    # The single-slot queue pool serializes concurrent sessions.
    engine = create_engine(
        f"sqlite+aiosqlite:///{uri}&uri=true",
        poolclass=AsyncAdaptedQueuePool,
        pool_size=1,
        max_overflow=0,
        hide_parameters=not show_query_values,
    )
    event.listen(engine.sync_engine, "engine_disposed", lambda _: holder.close())
    return engine


def create_session_factory(
    engine: AsyncEngine,
) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(bind=engine, expire_on_commit=False)


async def _populate_database(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        if conn.dialect.name == "sqlite":
            # Acquire SQLite's write lock up front via BEGIN IMMEDIATE so concurrent
            # startups serialize cleanly and DDL rolls back atomically on seed failure.
            conn = await conn.execution_options(
                **{SQLITE_WRITE_TRANSACTION_OPTION: True}
            )
        async with conn.begin():
            if conn.dialect.name == "postgresql":
                await conn.execute(
                    text("SELECT pg_advisory_xact_lock(:key)"),
                    {"key": _POSTGRES_INIT_LOCK_KEY},
                )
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
            "Initialized new database with {} default role(s).", len(DEFAULT_ROLES)
        )


def is_in_memory_sqlite_url(url: str | URL) -> bool:
    # SQLite treats an empty database path as `:memory:`, and `_create_in_memory_engine`
    # uses the memdb file system. A URL that cannot be parsed names no database at all.
    try:
        parsed = make_url(url)
    except ArgumentError:
        return False
    return parsed.drivername == "sqlite+aiosqlite" and (
        parsed.database in (None, "", ":memory:") or parsed.query.get("vfs") == "memdb"
    )


async def initialize_database(
    connection_string: str | None,
    require_persistent: bool = False,
    show_query_values: bool = False,
) -> AsyncEngine:
    """Creates the engine and the tables, seeding the default roles into a new database.

    A new database has no user accounts.

    Args:
        connection_string: The SQLAlchemy async connection string, or None for an
            in-memory aiosqlite database.
        require_persistent: Whether to refuse an in-memory database, so callers such as
            the CLI never report success for discarded changes.
        show_query_values: Whether the error of a failed query includes the values it was
            given, which can be secrets.

    Raises:
        PersistentDatabaseUnavailableError: If the configured database cannot be set up,
            or `require_persistent` is True and the database is in memory.
    """
    in_memory = connection_string is None or is_in_memory_sqlite_url(
        url=connection_string
    )
    if in_memory:
        if require_persistent:
            raise PersistentDatabaseUnavailableError(
                "No database is configured. Set `database` in the server configuration "
                "file or the CONSORTIUM_DATABASE_URL environment variable to a "
                "persistent database connection string."
                if connection_string is None
                else "The configured database is an in-memory database. Changes would "
                "be discarded when the command exits; configure a persistent database."
            )
        if connection_string is None:
            _logger.warning(
                "No database connection string configured. Using an in-memory "
                "aiosqlite database; data will not persist across restarts.",
            )
        else:
            _logger.info(
                "Using an in-memory aiosqlite database; data will not persist across "
                "restarts."
            )
        engine = _create_in_memory_engine(show_query_values=show_query_values)
    else:
        try:
            engine = create_engine(
                connection_string, hide_parameters=not show_query_values
            )
        except Exception as exc:
            raise PersistentDatabaseUnavailableError(
                "Failed to create the database engine from the configured connection "
                f"string ({_format_sanitized_error(exc=exc)})."
            ) from exc

    try:
        await _populate_database(engine=engine)
        return engine
    except Exception as exc:
        await engine.dispose()
        if in_memory:
            raise
        raise PersistentDatabaseUnavailableError(
            f"Failed to set up the database at '{engine.url}' "
            f"({_format_sanitized_error(exc=exc)})."
        ) from exc
    except BaseException:
        await engine.dispose()
        raise
