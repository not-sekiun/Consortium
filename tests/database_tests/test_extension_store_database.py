from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine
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
