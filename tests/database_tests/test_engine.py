import asyncio
import pathlib
import sqlite3
import uuid

import pytest
from loguru import logger
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from consortium.server.database import engine as engine_module
from consortium.server.database.database_models import (
    Base,
    RoleDBModel,
    UserAccountDBModel,
)
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
    is_in_memory_sqlite_url,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    IncompatibleDatabaseSchemaError,
    PersistentDatabaseUnavailableError,
)
from consortium.server.objects.role_objects import DEFAULT_ROLES

DEFAULT_ROLE_NAMES = {role.name for role in DEFAULT_ROLES}


async def _get_table_names(engine: AsyncEngine) -> set[str]:
    async with engine.connect() as conn:
        return await conn.run_sync(
            lambda sync_conn: set(inspect(sync_conn).get_table_names()),
        )


async def _get_roles(engine: AsyncEngine) -> list[RoleDBModel]:
    async with AsyncSession(engine) as session:
        result = await session.execute(select(RoleDBModel))
        return list(result.scalars().all())


async def _get_role_names(engine: AsyncEngine) -> set[str]:
    return {role.name for role in await _get_roles(engine=engine)}


async def _get_user_accounts(engine: AsyncEngine) -> list[UserAccountDBModel]:
    async with AsyncSession(engine) as session:
        result = await session.execute(select(UserAccountDBModel))
        return list(result.scalars().all())


def _sqlite_connection_string(path: pathlib.Path) -> str:
    return f"sqlite+aiosqlite:///{path.as_posix()}"


@pytest.mark.anyio
async def test_create_session_factory():
    engine = await initialize_database(connection_string=None)
    try:
        session_factory = create_session_factory(engine=engine)

        assert isinstance(session_factory, async_sessionmaker)
        assert session_factory.class_ is AsyncSession
        assert session_factory.kw["bind"] is engine
        assert session_factory.kw["expire_on_commit"] is False
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_defaults_to_in_memory_aiosqlite():
    warnings: list[str] = []
    sink_id = logger.add(
        lambda message: warnings.append(str(message)),
        level="WARNING",
    )
    try:
        engine = await initialize_database(connection_string=None)
        try:
            assert isinstance(engine, AsyncEngine)
            assert engine.url.drivername == "sqlite+aiosqlite"
            assert is_in_memory_sqlite_url(url=engine.url)
            assert any("in-memory aiosqlite database" in w for w in warnings)
        finally:
            await engine.dispose()
    finally:
        logger.remove(sink_id)


@pytest.mark.anyio
@pytest.mark.parametrize("require_persistent", [False, True])
@pytest.mark.parametrize(
    "bad_connection_string",
    [
        "not-a-valid-url",
        "sqlite:///:memory:",
        "unknown_dialect+driver://localhost/db",
    ],
)
async def test_initialize_database_rejects_an_invalid_connection_string(
    bad_connection_string: str, require_persistent: bool
):
    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=bad_connection_string,
            require_persistent=require_persistent,
        )


@pytest.mark.anyio
async def test_new_database_has_the_default_roles_and_no_accounts():
    engine = await initialize_database(connection_string=None)
    try:
        tables = await _get_table_names(engine=engine)
        assert set(Base.metadata.tables.keys()).issubset(tables)

        roles = {role.name: role for role in await _get_roles(engine=engine)}
        assert {
            name: (role.description, set(role.permissions))
            for name, role in roles.items()
        } == {
            role.name: (role.description, {str(p) for p in role.permissions})
            for role in DEFAULT_ROLES
        }
        assert all(role.role_id.version == 4 for role in roles.values())
        assert await _get_user_accounts(engine=engine) == []
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_sqlite_enforces_role_foreign_keys():
    engine = await initialize_database(connection_string=None)
    try:
        role = (await _get_roles(engine=engine))[0]
        async with AsyncSession(engine) as session:
            session.add(
                UserAccountDBModel(
                    username="alice", password_hash="pw", role_id=role.role_id
                )
            )
            await session.commit()

        with pytest.raises(IntegrityError):
            async with AsyncSession(engine) as session:
                await session.execute(
                    delete(RoleDBModel).where(RoleDBModel.role_id == role.role_id)
                )
                await session.commit()

        with pytest.raises(IntegrityError):
            async with AsyncSession(engine) as session:
                session.add(
                    UserAccountDBModel(
                        username="bob", password_hash="pw", role_id=uuid.uuid4()
                    )
                )
                await session.commit()
    finally:
        await engine.dispose()


@pytest.mark.anyio
@pytest.mark.parametrize(
    "connection_string", ["sqlite+aiosqlite:///:memory:", "sqlite+aiosqlite://"]
)
async def test_configured_in_memory_database_uses_the_in_memory_engine(
    connection_string: str,
):
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        engine = await initialize_database(connection_string=connection_string)
        try:
            assert is_in_memory_sqlite_url(url=engine.url)
            assert engine.pool.size() == 1
            assert warnings == []
        finally:
            await engine.dispose()
    finally:
        logger.remove(sink_id)


# SQLAlchemy closes the connection of a cancelled query. When it falls in the window
# between two loop turns depends on timing, so every one of them is tried.
@pytest.mark.anyio
async def test_the_in_memory_database_outlives_a_cancelled_query():
    engine = await initialize_database(connection_string=None)

    async def _query() -> None:
        async with engine.begin() as connection:
            await connection.execute(select(RoleDBModel))

    try:
        for loop_turns in range(40):
            task = asyncio.create_task(_query())
            for _ in range(loop_turns):
                await asyncio.sleep(0)
            task.cancel()
            await asyncio.wait({task})
            async with engine.begin() as connection:
                roles = (await connection.execute(select(RoleDBModel))).all()
            assert len(roles) == len(DEFAULT_ROLES)
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_in_memory_databases_are_separate_and_discarded():
    engines = [await initialize_database(connection_string=None) for _ in range(2)]
    try:
        async with engines[0].begin() as connection:
            await connection.execute(delete(RoleDBModel))
        async with engines[1].begin() as connection:
            assert (await connection.execute(select(RoleDBModel))).all()
    finally:
        for engine in engines:
            await engine.dispose()

    async with engines[1].begin() as connection:
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
    await engines[1].dispose()
    assert tables == []


@pytest.mark.anyio
async def test_in_memory_engine_isolates_concurrent_transactions():
    engine = await initialize_database(connection_string=None)
    try:
        write_flushed = asyncio.Event()

        async def writer() -> None:
            async with AsyncSession(engine) as session:
                session.add(
                    RoleDBModel(name="CONCURRENT", description="", permissions=[]),
                )
                await session.flush()
                write_flushed.set()
                await asyncio.sleep(0.05)
                await session.commit()

        async def reader() -> list[str]:
            await write_flushed.wait()
            async with AsyncSession(engine) as session:
                result = await session.execute(select(RoleDBModel.name))
                return list(result.scalars().all())

        _, names = await asyncio.gather(writer(), reader())
        assert "CONCURRENT" in names
        assert "CONCURRENT" in await _get_role_names(engine=engine)
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_does_not_reseed_existing_database(
    tmp_path: pathlib.Path,
):
    connection_string = _sqlite_connection_string(path=tmp_path / "consortium.db")

    first_engine = await initialize_database(connection_string=connection_string)
    try:
        assert await _get_role_names(engine=first_engine) == DEFAULT_ROLE_NAMES

        # A deleted default role must not be recreated on the next start.
        async with AsyncSession(first_engine) as session:
            await session.execute(
                delete(RoleDBModel).where(RoleDBModel.name == "SPECTATOR"),
            )
            await session.commit()
    finally:
        await first_engine.dispose()

    second_engine = await initialize_database(connection_string=connection_string)
    try:
        assert await _get_role_names(engine=second_engine) == DEFAULT_ROLE_NAMES - {
            "SPECTATOR"
        }
    finally:
        await second_engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_seeds_when_only_unrelated_tables_exist(
    tmp_path: pathlib.Path,
):
    connection_string = _sqlite_connection_string(path=tmp_path / "unrelated.db")

    pre_engine = create_async_engine(connection_string)
    try:
        async with pre_engine.begin() as conn:
            await conn.execute(text("CREATE TABLE unrelated_table (id INTEGER)"))
    finally:
        await pre_engine.dispose()

    engine = await initialize_database(connection_string=connection_string)
    try:
        assert await _get_role_names(engine=engine) == DEFAULT_ROLE_NAMES
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_failed_first_seed_does_not_suppress_subsequent_seeding(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    connection_string = _sqlite_connection_string(path=tmp_path / "retry_seed.db")

    # Duplicate names fail the insert; the tables created alongside it must roll back
    # too, or the next start would treat the database as initialized.
    monkeypatch.setattr(engine_module, "DEFAULT_ROLES", DEFAULT_ROLES * 2)
    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=connection_string,
        )

    monkeypatch.setattr(engine_module, "DEFAULT_ROLES", DEFAULT_ROLES)
    engine = await initialize_database(connection_string=connection_string)
    try:
        assert await _get_role_names(engine=engine) == DEFAULT_ROLE_NAMES
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_the_engine_is_disposed_when_setup_fails(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    connection_string = _sqlite_connection_string(path=tmp_path / "consortium.db")
    monkeypatch.setattr(engine_module, "DEFAULT_ROLES", DEFAULT_ROLES * 2)

    original_dispose = AsyncEngine.dispose
    disposed_engines: list[AsyncEngine] = []

    async def tracking_dispose(self: AsyncEngine, close: bool = True) -> None:
        disposed_engines.append(self)
        await original_dispose(self, close=close)

    monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)

    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(connection_string=connection_string)

    assert len(disposed_engines) == 1


@pytest.mark.anyio
@pytest.mark.parametrize(
    "connection_string",
    [None, "sqlite+aiosqlite:///:memory:", "sqlite+aiosqlite://"],
)
async def test_initialize_database_can_refuse_an_in_memory_database(
    connection_string: str | None,
):
    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=connection_string,
            require_persistent=True,
        )


@pytest.mark.anyio
@pytest.mark.parametrize("require_persistent", [False, True])
async def test_initialize_database_raises_when_the_database_cannot_be_opened(
    tmp_path: pathlib.Path, require_persistent: bool
):
    # Point at a file inside a non-existent directory so SQLite fails when opening it.
    connection_string = _sqlite_connection_string(
        path=tmp_path / "does_not_exist" / "nested" / "consortium.db"
    )

    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=connection_string,
            require_persistent=require_persistent,
        )


@pytest.mark.anyio
async def test_requiring_a_persistent_database_opens_file_backed_sqlite(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "strict.db"

    engine = await initialize_database(
        connection_string=_sqlite_connection_string(path=db_file),
        require_persistent=True,
    )
    try:
        assert db_file.exists()
        assert await _get_role_names(engine=engine) == DEFAULT_ROLE_NAMES
    finally:
        await engine.dispose()


def _create_old_plaintext_database(path: pathlib.Path) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.executescript(
            """
            CREATE TABLE roles (
                role_id CHAR(32) PRIMARY KEY,
                name VARCHAR NOT NULL UNIQUE,
                description VARCHAR NOT NULL,
                permissions JSON NOT NULL
            );
            CREATE TABLE user_accounts (
                user_account_id CHAR(32) PRIMARY KEY,
                username VARCHAR NOT NULL UNIQUE,
                password VARCHAR NOT NULL,
                role_id CHAR(32) NOT NULL
            );
            INSERT INTO user_accounts VALUES ('a', 'alice', 'plaintext-pw', 'r');
            """
        )
        connection.commit()
    finally:
        connection.close()


@pytest.mark.anyio
@pytest.mark.parametrize("require_persistent", [False, True])
async def test_initialize_database_rejects_a_plaintext_password_schema(
    tmp_path: pathlib.Path, require_persistent: bool
):
    db_file = tmp_path / "old.db"
    _create_old_plaintext_database(path=db_file)

    with pytest.raises(IncompatibleDatabaseSchemaError) as error:
        await initialize_database(
            connection_string=_sqlite_connection_string(path=db_file),
            require_persistent=require_persistent,
        )

    assert "plaintext" in str(error.value)
    assert "consortium account create" in str(error.value)
    assert "plaintext-pw" not in str(error.value)
    # The old file is left exactly as it was.
    connection = sqlite3.connect(db_file)
    try:
        columns = [
            row[1] for row in connection.execute("PRAGMA table_info(user_accounts)")
        ]
    finally:
        connection.close()
    assert columns == ["user_account_id", "username", "password", "role_id"]
