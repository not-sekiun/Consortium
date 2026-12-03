import pathlib

from loguru import logger
from sqlalchemy import inspect
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine
from sqlalchemy.pool import StaticPool

from consortium.server.database.database_models import Base, UserAccountDBModel
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.user_account_models import (
    PersistentUserAccountsFileModel,
)

IN_MEMORY_SQLITE_URL = "sqlite+aiosqlite:///:memory:"

_logger = logger.bind(
    logger_name="Database",
    logger_type=LoggerType.SERVER_LOGGER,
)


def _create_in_memory_engine() -> AsyncEngine:
    return create_async_engine(
        IN_MEMORY_SQLITE_URL,
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )


def get_engine(connection_string: str | None = None) -> AsyncEngine:
    if connection_string is None:
        return _create_in_memory_engine()

    try:
        return create_async_engine(connection_string)
    except Exception as exc:
        _logger.warning(
            "Failed to create database engine ({}). Falling back to in-memory "
            "aiosqlite database.",
            exc,
        )
        return _create_in_memory_engine()


async def create_tables(engine: AsyncEngine) -> bool:
    async with engine.begin() as conn:
        existing_tables = await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names()),
        )
        is_newly_initialized = not any(
            table_name in existing_tables for table_name in Base.metadata.tables
        )
        await conn.run_sync(Base.metadata.create_all)
    return is_newly_initialized


async def _seed_default_user_accounts(
    engine: AsyncEngine,
    default_user_accounts_file: pathlib.Path,
) -> None:
    user_accounts = PersistentUserAccountsFileModel.model_validate_json(
        default_user_accounts_file.read_text(encoding="utf-8"),
    ).root
    async with AsyncSession(engine) as session:
        session.add_all(
            [
                UserAccountDBModel(
                    username=account.username,
                    password=account.password,
                    role=account.role,
                )
                for account in user_accounts
            ],
        )
        await session.commit()
    _logger.info(
        "Initialized new database with {} default user account(s).",
        len(user_accounts),
    )


async def _populate_database(
    engine: AsyncEngine,
    default_user_accounts_file: pathlib.Path,
) -> None:
    is_newly_initialized = await create_tables(engine=engine)
    if is_newly_initialized:
        await _seed_default_user_accounts(
            engine=engine,
            default_user_accounts_file=default_user_accounts_file,
        )


def _is_in_memory_sqlite(engine: AsyncEngine) -> bool:
    return (
        engine.url.drivername == "sqlite+aiosqlite"
        and engine.url.database == ":memory:"
    )


async def initialize_database(
    connection_string: str | None,
    default_user_accounts_file: pathlib.Path,
) -> AsyncEngine:
    engine = get_engine(connection_string=connection_string)
    using_in_memory = _is_in_memory_sqlite(engine=engine)
    try:
        await _populate_database(
            engine=engine,
            default_user_accounts_file=default_user_accounts_file,
        )
        return engine
    except Exception as exc:
        if using_in_memory:
            await engine.dispose()
            raise
        _logger.warning(
            "Failed to set up database at '{}' ({}). Falling back to in-memory "
            "aiosqlite database.",
            engine.url,
            exc,
        )
        await engine.dispose()
        fallback_engine = _create_in_memory_engine()
        await _populate_database(
            engine=fallback_engine,
            default_user_accounts_file=default_user_accounts_file,
        )
        return fallback_engine
