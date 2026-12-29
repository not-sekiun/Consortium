import asyncio
import pathlib
from collections.abc import AsyncIterator

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from consortium.server.database.database_models import Base
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.extension_store_database import ExtensionStoreDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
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


async def test_concurrent_puts_and_deletes_on_file_backed_sqlite_do_not_fail(
    tmp_path: pathlib.Path,
):
    path = (tmp_path / "extension_store.db").as_posix()
    engine = create_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        database = ExtensionStoreDatabase(
            session_factory=create_session_factory(engine=engine)
        )

        async def writer(worker_id: int) -> None:
            for iteration in range(15):
                await database.put(
                    "ns", "col", "contested", {"worker": worker_id, "i": iteration}
                )
                if iteration % 3 == 0:
                    await database.delete("ns", "col", "contested")

        await asyncio.gather(*(writer(i) for i in range(4)))
        await database.put("ns", "col", "contested", {"final": True})
        assert await database.get("ns", "col", "contested") == {"final": True}
    finally:
        await engine.dispose()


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
