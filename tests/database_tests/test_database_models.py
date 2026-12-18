import pathlib
from datetime import UTC, datetime, timedelta, timezone

import pytest
from sqlalchemy.exc import StatementError
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from consortium.server.database.database_models import Base, ExtensionStoreEntryDBModel


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _entry(datetime_updated: datetime) -> ExtensionStoreEntryDBModel:
    return ExtensionStoreEntryDBModel(
        namespace="namespace",
        collection="collection",
        key="key",
        value=None,
        datetime_updated=datetime_updated,
    )


async def _write_then_reload(db_file: pathlib.Path, written: datetime) -> datetime:
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with AsyncSession(engine) as session, session.begin():
            session.add(_entry(datetime_updated=written))
    finally:
        await engine.dispose()

    # A fresh engine, so the value comes from the file rather than the identity map.
    engine = create_async_engine(url)
    try:
        async with AsyncSession(engine) as session:
            entry = await session.get(
                ExtensionStoreEntryDBModel, ("namespace", "collection", "key")
            )
            assert entry is not None
            return entry.datetime_updated
    finally:
        await engine.dispose()


@pytest.mark.anyio
async def test_utc_datetime_round_trips_through_sqlite(tmp_path: pathlib.Path):
    written = datetime(2026, 12, 7, 12, 30, 15, 123456, tzinfo=UTC)

    loaded = await _write_then_reload(db_file=tmp_path / "db.sqlite", written=written)

    assert loaded == written
    assert loaded.utcoffset() == timedelta(0)


@pytest.mark.anyio
async def test_non_utc_datetime_is_stored_as_the_same_instant(tmp_path: pathlib.Path):
    written = datetime(2026, 12, 7, 20, 30, tzinfo=timezone(timedelta(hours=8)))

    loaded = await _write_then_reload(db_file=tmp_path / "db.sqlite", written=written)

    assert loaded == written
    assert loaded.utcoffset() == timedelta(0)


@pytest.mark.anyio
async def test_naive_datetime_is_rejected(tmp_path: pathlib.Path):
    with pytest.raises(StatementError, match="timezone-aware"):
        await _write_then_reload(
            db_file=tmp_path / "db.sqlite", written=datetime(2026, 12, 7, 12, 30)
        )
