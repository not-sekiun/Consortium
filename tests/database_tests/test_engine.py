import pathlib

import pytest
from sqlalchemy import delete, inspect, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.server.database.database_models import Base, UserAccountDBModel
from consortium.server.database.engine import (
    get_engine,
    initialize_database,
)

DEFAULT_USER_ACCOUNTS_FILE = (
    pathlib.Path(__file__).parents[2] / "data" / "server" / "user_accounts.json"
)


async def _get_table_names(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names()),
        )


async def _get_user_accounts(engine: AsyncEngine) -> list[UserAccountDBModel]:
    async with AsyncSession(engine) as session:
        result = await session.execute(select(UserAccountDBModel))
        return list(result.scalars().all())


@pytest.mark.anyio
async def test_get_engine_defaults_to_in_memory_aiosqlite():
    engine = get_engine()
    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "sqlite+aiosqlite"
        assert engine.url.database == ":memory:"
    finally:
        await engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_connection_string",
    [
        "not-a-valid-url",
        "sqlite:///:memory:",
        "unknown_dialect+driver://localhost/db",
    ],
)
async def test_get_engine_falls_back_to_in_memory_aiosqlite_on_creation_error(
    bad_connection_string: str,
):
    engine = get_engine(connection_string=bad_connection_string)
    try:
        assert isinstance(engine, AsyncEngine)
        assert engine.url.drivername == "sqlite+aiosqlite"
        assert engine.url.database == ":memory:"
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_creates_tables_and_seeds_default_accounts():
    engine = await initialize_database(
        connection_string=None,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
    )
    try:
        tables = await _get_table_names(engine=engine)
        assert set(Base.metadata.tables.keys()).issubset(tables)

        accounts = await _get_user_accounts(engine=engine)
        assert {(a.username, a.password, a.role) for a in accounts} == {
            ("admin", "admin", "ADMIN"),
            ("operator", "operator", "OPERATOR"),
            ("spectator", "spectator", "SPECTATOR"),
        }
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_does_not_reseed_existing_database(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "consortium.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    first_engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
    )
    try:
        accounts = await _get_user_accounts(engine=first_engine)
        assert len(accounts) == 3

        # Remove one default account so we can verify re-initialization does not re-add it.
        async with AsyncSession(first_engine) as session:
            await session.execute(
                delete(UserAccountDBModel).where(
                    UserAccountDBModel.username == "spectator",
                ),
            )
            await session.commit()
    finally:
        await first_engine.dispose()

    second_engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
    )
    try:
        accounts = await _get_user_accounts(engine=second_engine)
        assert {a.username for a in accounts} == {"admin", "operator"}
    finally:
        await second_engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_falls_back_to_in_memory_on_setup_error(
    tmp_path: pathlib.Path,
):
    # Point at a file inside a non-existent directory so SQLite fails when opening it.
    missing_dir_db = tmp_path / "does_not_exist" / "nested" / "consortium.db"
    connection_string = f"sqlite+aiosqlite:///{missing_dir_db.as_posix()}"

    engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
    )
    try:
        assert engine.url.drivername == "sqlite+aiosqlite"
        assert engine.url.database == ":memory:"
        tables = await _get_table_names(engine=engine)
        assert set(Base.metadata.tables.keys()).issubset(tables)

        accounts = await _get_user_accounts(engine=engine)
        assert {a.username for a in accounts} == {"admin", "operator", "spectator"}
    finally:
        await engine.dispose()
