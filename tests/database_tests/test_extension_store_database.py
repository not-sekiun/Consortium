import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.engine import create_session_factory
from consortium.server.database.extension_store_database import ExtensionStoreDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from tests.database_helpers import create_in_memory_test_engine

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    engine = await create_in_memory_test_engine()
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def database(engine: AsyncEngine) -> ExtensionStoreDatabase:
    return ExtensionStoreDatabase(session_factory=create_session_factory(engine=engine))


def _losing_races(database: ExtensionStoreDatabase, races: list[Exception]) -> None:
    """Makes the next `put` attempts lose a race, one per error in `races`."""
    real_session = database._session

    @asynccontextmanager
    async def session(action: str):
        if races:
            raise races.pop(0)
        async with real_session(action=action) as opened:
            yield opened

    database._session = session


def _insert_race() -> DatabaseIntegrityError:
    error = DatabaseIntegrityError(message="Failed to write the extension store entry.")
    error.__cause__ = IntegrityError("INSERT", {}, Exception("duplicate key"))
    return error


@pytest.mark.parametrize(
    "race",
    [_insert_race, lambda: StaleDataError("0 rows matched")],
    ids=["concurrent-insert", "concurrent-delete"],
)
async def test_put_retries_once_after_losing_a_race(database, race):
    _losing_races(database, [race()])

    await database.put("ns", "col", "key", {"value": 1})

    assert await database.get("ns", "col", "key") == {"value": 1}


async def test_put_raises_the_integrity_error_after_losing_twice(database):
    _losing_races(database, [_insert_race(), _insert_race()])

    with pytest.raises(DatabaseIntegrityError):
        await database.put("ns", "col", "key", 1)


async def test_put_wraps_a_stale_row_after_losing_twice(database):
    _losing_races(database, [StaleDataError("0 rows"), StaleDataError("0 rows")])

    with pytest.raises(BaseDatabaseError) as error:
        await database.put("ns", "col", "key", 1)

    assert isinstance(error.value.__cause__, StaleDataError)


# Python considers these equal, but they are different JSON values.
@pytest.mark.parametrize(
    ("old", "new"), [(1, True), (0, False), ({"on": 1}, {"on": True})]
)
async def test_put_replaces_a_value_that_compares_equal(database, old, new):
    await database.put("ns", "col", "key", old)
    await database.put("ns", "col", "key", new)

    assert repr(await database.get("ns", "col", "key")) == repr(new)


async def test_get_all_matches_the_case_of_the_prefix(database):
    for key in ("job:1", "Job:1", "JOB:1", "job_1", "jo"):
        await database.put("ns", "col", key, key)

    assert list(await database.get_all("ns", "col", key_prefix="job:")) == ["job:1"]
    # Not a pattern.
    assert await database.get_all("ns", "col", key_prefix="job%") == {}


@pytest.mark.parametrize("failure", ["unreachable", "refused by the server"])
async def test_a_failure_to_connect_is_a_database_error(failure):
    async def _refuse(reader, writer):
        await reader.read(1024)
        fields = b"SFATAL\0VFATAL\0C53300\0Mtoo many connections\0\0"
        writer.write(b"E" + (len(fields) + 4).to_bytes(4) + fields)
        await writer.drain()
        writer.close()

    server = await asyncio.start_server(_refuse, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    if failure == "unreachable":
        server.close()
    engine = create_async_engine(
        f"postgresql+asyncpg://user:password@127.0.0.1:{port}/db",
        connect_args={"ssl": False},
    )
    database = ExtensionStoreDatabase(
        session_factory=create_session_factory(engine=engine)
    )
    try:
        with pytest.raises(BaseDatabaseError):
            await asyncio.wait_for(database.get("ns", "col", "key"), timeout=10)
    finally:
        server.close()
        await engine.dispose()
