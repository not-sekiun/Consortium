import asyncio
import json
import pathlib

import pytest
from loguru import logger
from sqlalchemy import delete, inspect, select, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from consortium.server.database.database_models import Base, UserAccountDBModel
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    PersistentDatabaseUnavailableError,
)
from consortium.server.exceptions.service_exceptions.paths_service_exceptions import (
    ConsortiumUserAccountsFileSystemError,
)
from consortium.server.services.paths_service import PathsService

DEFAULT_USER_ACCOUNTS_FILE = (
    pathlib.Path(__file__).parents[2] / "data" / "server" / "user_accounts.json"
)
DEFAULT_VALID_ROLES = {"ADMIN", "OPERATOR", "SPECTATOR"}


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
async def test_create_session_factory():
    engine = await initialize_database(
        connection_string=None,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
        valid_roles=DEFAULT_VALID_ROLES,
    )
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
        engine = await initialize_database(
            connection_string=None,
            default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
            valid_roles=DEFAULT_VALID_ROLES,
        )
        try:
            assert isinstance(engine, AsyncEngine)
            assert engine.url.drivername == "sqlite+aiosqlite"
            assert engine.url.database == ":memory:"
            assert any("in-memory aiosqlite database" in w for w in warnings)
        finally:
            await engine.dispose()
    finally:
        logger.remove(sink_id)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "bad_connection_string",
    [
        "not-a-valid-url",
        "sqlite:///:memory:",
        "unknown_dialect+driver://localhost/db",
    ],
)
async def test_initialize_database_falls_back_to_in_memory_aiosqlite_on_creation_error(
    bad_connection_string: str,
):
    engine = await initialize_database(
        connection_string=bad_connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
        valid_roles=DEFAULT_VALID_ROLES,
    )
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
        valid_roles=DEFAULT_VALID_ROLES,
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
async def test_in_memory_engine_isolates_concurrent_transactions():
    engine = await initialize_database(
        connection_string=None,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
        valid_roles=DEFAULT_VALID_ROLES,
    )
    try:
        write_flushed = asyncio.Event()

        async def writer() -> None:
            async with AsyncSession(engine) as session:
                session.add(
                    UserAccountDBModel(
                        username="concurrent_user",
                        password="pw",
                        role="OPERATOR",
                    ),
                )
                await session.flush()
                write_flushed.set()
                await asyncio.sleep(0.05)
                await session.commit()

        async def reader() -> list[str]:
            await write_flushed.wait()
            async with AsyncSession(engine) as session:
                result = await session.execute(select(UserAccountDBModel.username))
                return list(result.scalars().all())

        _, usernames = await asyncio.gather(writer(), reader())
        assert "concurrent_user" in usernames
        accounts = await _get_user_accounts(engine=engine)
        assert "concurrent_user" in {a.username for a in accounts}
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
        valid_roles=DEFAULT_VALID_ROLES,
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
        valid_roles=DEFAULT_VALID_ROLES,
    )
    try:
        accounts = await _get_user_accounts(engine=second_engine)
        assert {a.username for a in accounts} == {"admin", "operator"}
    finally:
        await second_engine.dispose()


@pytest.mark.anyio
async def test_initialize_database_seeds_when_only_unrelated_tables_exist(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "unrelated.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    pre_engine = create_async_engine(connection_string)
    try:
        async with pre_engine.begin() as conn:
            await conn.execute(text("CREATE TABLE unrelated_table (id INTEGER)"))
    finally:
        await pre_engine.dispose()

    engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
        valid_roles=DEFAULT_VALID_ROLES,
    )
    try:
        accounts = await _get_user_accounts(engine=engine)
        assert {a.username for a in accounts} == {"admin", "operator", "spectator"}
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_failed_first_seed_does_not_suppress_subsequent_seeding(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "retry_seed.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    seed_file = tmp_path / "user_accounts.json"

    # First attempt has an invalid role and must fail before leaving tables behind.
    seed_file.write_text(
        json.dumps([{"username": "admin", "password": "pw", "role": "UNKNOWN_ROLE"}]),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="Invalid role 'UNKNOWN_ROLE'"):
        await initialize_database(
            connection_string=connection_string,
            default_user_accounts_file=seed_file,
            valid_roles=DEFAULT_VALID_ROLES,
        )

    # Fix the seed file and re-run initialization against the same persistent DB.
    seed_file.write_text(
        json.dumps([{"username": "admin", "password": "pw", "role": "ADMIN"}]),
        encoding="utf-8",
    )
    engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=seed_file,
        valid_roles=DEFAULT_VALID_ROLES,
    )
    try:
        accounts = await _get_user_accounts(engine=engine)
        assert {(a.username, a.role) for a in accounts} == {("admin", "ADMIN")}
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_seed_failure_does_not_leak_passwords_and_disposes_fallback_engine(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    db_file = tmp_path / "dup_seed.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    secret_password = "super-secret-seed-password-999"
    seed_file = tmp_path / "user_accounts.json"
    seed_file.write_text(
        json.dumps(
            [
                {"username": "admin", "password": secret_password, "role": "ADMIN"},
                {"username": "admin", "password": secret_password, "role": "ADMIN"},
            ],
        ),
        encoding="utf-8",
    )

    original_dispose = AsyncEngine.dispose
    disposed_engines: list[AsyncEngine] = []

    async def tracking_dispose(self: AsyncEngine, close: bool = True) -> None:
        disposed_engines.append(self)
        await original_dispose(self, close=close)

    monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)

    warnings: list[str] = []
    sink_id = logger.add(
        lambda message: warnings.append(str(message)),
        level="WARNING",
    )
    try:
        with pytest.raises(ValueError, match="Duplicate username 'admin'"):
            await initialize_database(
                connection_string=connection_string,
                default_user_accounts_file=seed_file,
                valid_roles=DEFAULT_VALID_ROLES,
            )
    finally:
        logger.remove(sink_id)

    # Seed validation fails without triggering a fallback engine; the primary engine
    # must still be disposed and no password may appear in logs.
    assert len(disposed_engines) == 1
    assert all(secret_password not in w for w in warnings)


@pytest.mark.anyio
async def test_fallback_engine_is_disposed_when_fallback_setup_fails(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
):
    missing_dir_db = tmp_path / "does_not_exist" / "nested" / "consortium.db"
    connection_string = f"sqlite+aiosqlite:///{missing_dir_db.as_posix()}"
    missing_seed_file = tmp_path / "missing_user_accounts.json"

    original_dispose = AsyncEngine.dispose
    disposed_engines: list[AsyncEngine] = []

    async def tracking_dispose(self: AsyncEngine, close: bool = True) -> None:
        disposed_engines.append(self)
        await original_dispose(self, close=close)

    monkeypatch.setattr(AsyncEngine, "dispose", tracking_dispose)

    with pytest.raises(ConsortiumUserAccountsFileSystemError):
        await initialize_database(
            connection_string=connection_string,
            default_user_accounts_file=missing_seed_file,
            valid_roles=DEFAULT_VALID_ROLES,
        )

    assert len(disposed_engines) == 2


@pytest.mark.anyio
async def test_persistent_database_starts_without_seed_file_and_fresh_db_requires_it(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "persistent.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    server_data_dir = tmp_path / "server_data"
    server_data_dir.mkdir()
    (server_data_dir / "role_permissions.json").write_text("{}", encoding="utf-8")
    seed_file = server_data_dir / "user_accounts.json"
    seed_file.write_text(
        DEFAULT_USER_ACCOUNTS_FILE.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    first_engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=seed_file,
        valid_roles=DEFAULT_VALID_ROLES,
    )
    await first_engine.dispose()

    # Delete the seed file after initialization: both preflight validation and
    # subsequent DB startup must succeed against the already-initialized DB.
    seed_file.unlink()
    paths_service = PathsService(server_data_directory=server_data_dir)
    paths_service._run_preflight_path_validations()

    second_engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=seed_file,
        valid_roles=DEFAULT_VALID_ROLES,
    )
    try:
        accounts = await _get_user_accounts(engine=second_engine)
        assert {a.username for a in accounts} == {"admin", "operator", "spectator"}
    finally:
        await second_engine.dispose()

    # A brand-new DB without the seed file must fail with the typed filesystem error.
    with pytest.raises(ConsortiumUserAccountsFileSystemError):
        await initialize_database(
            connection_string=None,
            default_user_accounts_file=seed_file,
            valid_roles=DEFAULT_VALID_ROLES,
        )


@pytest.mark.anyio
async def test_initialize_database_falls_back_to_in_memory_on_setup_error(
    tmp_path: pathlib.Path,
):
    # Point at a file inside a non-existent directory so SQLite fails when opening it.
    missing_dir_db = tmp_path / "does_not_exist" / "nested" / "consortium.db"
    connection_string = f"sqlite+aiosqlite:///{missing_dir_db.as_posix()}"

    warnings: list[str] = []
    sink_id = logger.add(
        lambda message: warnings.append(str(message)),
        level="WARNING",
    )
    try:
        engine = await initialize_database(
            connection_string=connection_string,
            default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
            valid_roles=DEFAULT_VALID_ROLES,
        )
        try:
            assert engine.url.drivername == "sqlite+aiosqlite"
            assert engine.url.database == ":memory:"
            assert any(
                "Falling back to an in-memory aiosqlite database" in w for w in warnings
            )
            tables = await _get_table_names(engine=engine)
            assert set(Base.metadata.tables.keys()).issubset(tables)

            accounts = await _get_user_accounts(engine=engine)
            assert {a.username for a in accounts} == {"admin", "operator", "spectator"}
        finally:
            await engine.dispose()
    finally:
        logger.remove(sink_id)


@pytest.mark.anyio
@pytest.mark.parametrize(
    "connection_string",
    [
        None,
        "sqlite+aiosqlite:///:memory:",
        "not-a-valid-url",
        "unknown_dialect+driver://localhost/db",
    ],
)
async def test_initialize_database_strict_rejects_unconfigured_in_memory_or_invalid(
    connection_string: str | None,
):
    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=connection_string,
            default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
            valid_roles=DEFAULT_VALID_ROLES,
            allow_in_memory_fallback=False,
        )


@pytest.mark.anyio
async def test_initialize_database_strict_raises_on_unreachable_db(
    tmp_path: pathlib.Path,
):
    missing_dir_db = tmp_path / "does_not_exist" / "nested" / "consortium.db"
    connection_string = f"sqlite+aiosqlite:///{missing_dir_db.as_posix()}"

    with pytest.raises(PersistentDatabaseUnavailableError):
        await initialize_database(
            connection_string=connection_string,
            default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
            valid_roles=DEFAULT_VALID_ROLES,
            allow_in_memory_fallback=False,
        )


@pytest.mark.anyio
async def test_initialize_database_strict_opens_file_backed_sqlite(
    tmp_path: pathlib.Path,
):
    db_file = tmp_path / "strict.db"
    connection_string = f"sqlite+aiosqlite:///{db_file.as_posix()}"

    engine = await initialize_database(
        connection_string=connection_string,
        default_user_accounts_file=DEFAULT_USER_ACCOUNTS_FILE,
        valid_roles=DEFAULT_VALID_ROLES,
        allow_in_memory_fallback=False,
    )
    try:
        assert db_file.exists()
        accounts = await _get_user_accounts(engine=engine)
        assert {a.username for a in accounts} == {"admin", "operator", "spectator"}
    finally:
        await engine.dispose()
