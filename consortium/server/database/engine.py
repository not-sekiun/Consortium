import pathlib
import uuid
from collections.abc import Collection

from loguru import logger
from pydantic import ValidationError
from sqlalchemy import insert, inspect
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import AsyncAdaptedQueuePool

from consortium.server.database.database_models import Base, UserAccountDBModel
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.server.exceptions.service_exceptions.paths_service_exceptions import (
    ConsortiumUserAccountsFileSystemError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.user_account_models import (
    PersistentUserAccountModel,
    PersistentUserAccountsFileModel,
)
from consortium.server.utils import format_validation_error, wrap_filesystem_errors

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


def _create_in_memory_engine() -> AsyncEngine:
    # A single-slot queue pool keeps the `:memory:` SQLite connection alive across
    # checkouts while serializing concurrent sessions so overlapping transactions never
    # share one connection and clobber each other's commits or rollbacks.
    return create_async_engine(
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
        return create_async_engine(connection_string)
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


def _read_seed_user_accounts_text(default_user_accounts_file: pathlib.Path) -> str:
    with wrap_filesystem_errors(
        error_type=ConsortiumUserAccountsFileSystemError,
        operation="read the default user accounts file",
        path=default_user_accounts_file,
    ):
        if not default_user_accounts_file.exists():
            raise ConsortiumUserAccountsFileSystemError(
                operation="read the default user accounts file",
                path=str(default_user_accounts_file),
                underlying_error="No file exists at this path.",
            )
        if not default_user_accounts_file.is_file():
            raise ConsortiumUserAccountsFileSystemError(
                operation="read the default user accounts file",
                path=str(default_user_accounts_file),
                underlying_error=(
                    "The path points to an existing directory where a file was "
                    "expected."
                ),
            )
        return default_user_accounts_file.read_text(encoding="utf-8")


def _load_seed_user_accounts(
    default_user_accounts_file: pathlib.Path,
    valid_roles: Collection[str],
) -> list[PersistentUserAccountModel]:
    seed_text = _read_seed_user_accounts_text(
        default_user_accounts_file=default_user_accounts_file,
    )
    user_accounts = PersistentUserAccountsFileModel.model_validate_json(seed_text).root
    valid_role_set = set(valid_roles)
    seen_usernames: set[str] = set()
    for account in user_accounts:
        if account.username in seen_usernames:
            raise ValueError(
                f"Duplicate username '{account.username}' in default user accounts file.",
            )
        if account.role not in valid_role_set:
            raise ValueError(
                f"Invalid role '{account.role}' for user account '{account.username}' "
                "in default user accounts file.",
            )
        seen_usernames.add(account.username)
    return user_accounts


async def _populate_database(
    engine: AsyncEngine,
    default_user_accounts_file: pathlib.Path,
    valid_roles: Collection[str],
) -> None:
    async with engine.begin() as conn:
        existing_tables = await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names()),
        )
        needs_user_accounts_seed = (
            UserAccountDBModel.__tablename__ not in existing_tables
        )
        # Validate and load the seed file before creating tables so a malformed seed
        # file fails without leaving behind empty tables that would suppress seeding
        # on the next startup.
        seed_accounts = (
            _load_seed_user_accounts(
                default_user_accounts_file=default_user_accounts_file,
                valid_roles=valid_roles,
            )
            if needs_user_accounts_seed
            else []
        )
        await conn.run_sync(Base.metadata.create_all)
        if seed_accounts:
            await conn.execute(
                insert(UserAccountDBModel),
                [
                    {
                        "user_account_id": uuid.uuid4(),
                        "username": account.username,
                        "password": account.password,
                        "role": account.role,
                    }
                    for account in seed_accounts
                ],
            )
    if seed_accounts:
        _logger.info(
            "Initialized new database with {} default user account(s).",
            len(seed_accounts),
        )


def _is_in_memory_sqlite(engine: AsyncEngine) -> bool:
    return (
        engine.url.drivername == "sqlite+aiosqlite"
        and engine.url.database == ":memory:"
    )


async def _initialize_persistent_database(
    connection_string: str | None,
    default_user_accounts_file: pathlib.Path,
    valid_roles: Collection[str],
) -> AsyncEngine:
    if connection_string is None:
        raise PersistentDatabaseUnavailableError(
            "No database is configured. Set `database` in the server configuration "
            "file or the CONSORTIUM_DATABASE_URL environment variable to a persistent "
            "database connection string."
        )
    try:
        engine = create_async_engine(connection_string)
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
        await _populate_database(
            engine=engine,
            default_user_accounts_file=default_user_accounts_file,
            valid_roles=valid_roles,
        )
        return engine
    except (
        ConsortiumUserAccountsFileSystemError,
        UnicodeDecodeError,
        ValidationError,
        ValueError,
    ):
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
    default_user_accounts_file: pathlib.Path,
    valid_roles: Collection[str],
    allow_in_memory_fallback: bool = True,
) -> AsyncEngine:
    """Creates the engine, creates tables and seeds default user accounts.

    Args:
        connection_string: The SQLAlchemy async connection string, or None.
        default_user_accounts_file: The seed file used when the user accounts table
            does not yet exist.
        valid_roles: The roles seed accounts may hold.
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
            default_user_accounts_file=default_user_accounts_file,
            valid_roles=valid_roles,
        )
    engine = _get_engine(connection_string=connection_string)
    using_in_memory = _is_in_memory_sqlite(engine=engine)
    try:
        await _populate_database(
            engine=engine,
            default_user_accounts_file=default_user_accounts_file,
            valid_roles=valid_roles,
        )
        return engine
    except (
        ConsortiumUserAccountsFileSystemError,
        UnicodeDecodeError,
        ValidationError,
        ValueError,
    ):
        # Seed file errors are independent of the database backend; fail loudly instead
        # of falling back to in-memory only to fail on the same file.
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
        await _populate_database(
            engine=fallback_engine,
            default_user_accounts_file=default_user_accounts_file,
            valid_roles=valid_roles,
        )
        return fallback_engine
    except BaseException:
        await fallback_engine.dispose()
        raise
