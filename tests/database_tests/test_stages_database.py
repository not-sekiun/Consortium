import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from consortium.api.models.enums import StageSourceType
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
)
from consortium.server.database.stages_database import StagesDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.objects.stage_objects import StageRecord, StageRefusal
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
def database(engine: AsyncEngine) -> StagesDatabase:
    return StagesDatabase(session_factory=create_session_factory(engine=engine))


# In a file, where unlike in memory several connections write at the same time.
@pytest.fixture
async def file_database(tmp_path: Path) -> AsyncIterator[StagesDatabase]:
    engine = await initialize_database(
        connection_string=f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    )
    try:
        yield StagesDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()


def make_record(
    key: str | None = None,
    name: str = "stage",
    description: str = "",
    resource_id: uuid.UUID | None = None,
    allowed_listener_ids: frozenset[uuid.UUID] | None = None,
    max_downloads: int | None = None,
    enabled: bool = True,
) -> StageRecord:
    return StageRecord(
        stage_id=uuid.uuid4(),
        source_type=StageSourceType.ASSET,
        resource_id=resource_id or uuid.uuid4(),
        key=key,
        name=name,
        description=description,
        allowed_listener_ids=allowed_listener_ids,
        max_downloads=max_downloads,
        enabled=enabled,
        download_count=0,
        reset_generation=0,
        stage_data={"nested": [1]},
        datetime_created=datetime.now(UTC),
        datetime_last_served=None,
    )


async def test_create_round_trips_every_field(database: StagesDatabase):
    record = replace(
        make_record(
            key="a/b",
            allowed_listener_ids=frozenset({uuid.uuid4(), uuid.uuid4()}),
            max_downloads=2,
        ),
        datetime_created=datetime(2026, 1, 1, 9, tzinfo=timezone(timedelta(hours=8))),
    )

    created = await database.create(record=record)

    assert created == record
    found = await database.find(stage_id=record.stage_id)
    assert found == record
    assert found.datetime_created.utcoffset() == timedelta(0)
    assert await database.find_by_key(key="a/b") == record


async def test_any_listener_is_stored_as_sql_null(
    database: StagesDatabase, engine: AsyncEngine
):
    await database.create(record=make_record())

    async with engine.connect() as connection:
        count = await connection.scalar(
            text("SELECT count(*) FROM stages WHERE allowed_listener_ids IS NULL")
        )

    assert count == 1


@pytest.mark.parametrize("key", ["missing", "nul\x00", "surrogate-\ud800"])
async def test_find_by_key_of_what_is_not_stored(database: StagesDatabase, key: str):
    assert await database.find_by_key(key=key) is None


async def test_lookups_of_a_stage_that_is_not_stored(database: StagesDatabase):
    assert await database.find(stage_id=uuid.uuid4()) is None
    assert await database.delete(stage_id=uuid.uuid4()) is None
    assert await database.update(stage_id=uuid.uuid4(), name="x") == (None, False)
    assert (
        await database.reserve_download(stage_id=uuid.uuid4(), listener_id=None) is None
    )
    assert (
        await database.confirm_download(
            stage_id=uuid.uuid4(), listener_id=None, reset_generation=0
        )
        is None
    )
    await database.release_download(stage_id=uuid.uuid4(), reset_generation=0)


async def test_nul_is_replaced_in_text_columns(database: StagesDatabase):
    record = make_record(name="a\x00", description="b\x00")

    created = await database.create(record=record)
    assert (created.name, created.description) == ("a\ufffd", "b\ufffd")

    updated, changed = await database.update(
        stage_id=record.stage_id, name="c\x00", description="d\x00"
    )
    assert (updated.name, updated.description) == ("c\ufffd", "d\ufffd")
    assert changed is True


async def test_a_key_is_unique(database: StagesDatabase):
    await database.create(record=make_record(key="taken"))
    other = await database.create(record=make_record())

    with pytest.raises(DatabaseIntegrityError):
        await database.create(record=make_record(key="taken"))
    with pytest.raises(DatabaseIntegrityError):
        await database.update(stage_id=other.stage_id, name="Renamed", key="taken")

    assert await database.find(stage_id=other.stage_id) == other
    assert len(await database.get_all()) == 2


async def test_update_reports_whether_anything_changed(database: StagesDatabase):
    record = await database.create(record=make_record(key="k", max_downloads=1))

    _, changed = await database.update(
        stage_id=record.stage_id,
        name=record.name,
        key="k",
        allowed_listener_ids=None,
        max_downloads=1,
        enabled=True,
        reset_download_count=True,
        stage_data={"nested": [1]},
    )
    assert changed is False

    # 1 and True are equal in Python, not in JSON.
    updated, changed = await database.update(
        stage_id=record.stage_id, stage_data={"nested": [True]}
    )
    assert changed is True
    assert updated.stage_data["nested"][0] is True
    found = await database.find(stage_id=record.stage_id)
    assert found.stage_data["nested"][0] is True

    cleared, changed = await database.update(
        stage_id=record.stage_id, key=None, max_downloads=None
    )
    assert changed is True
    assert (cleared.key, cleared.max_downloads) == (None, None)


async def test_get_all_filters_searches_sorts_and_pages(database: StagesDatabase):
    resource_id = uuid.uuid4()
    first = await database.create(
        record=make_record(name="zulu", key="updates/one", resource_id=resource_id)
    )
    second = await database.create(
        record=make_record(name="Alpha", description="second", enabled=False)
    )

    for filters, expected in (
        ({}, [first, second]),
        ({"resource_id": resource_id}, [first]),
        ({"enabled": False}, [second]),
        ({"search": "UPDATES/"}, [first]),
        ({"search": "second"}, [second]),
        ({"search": "ZUL"}, [first]),
        ({"sort": "name"}, [second, first]),
        ({"sort": "-datetime_created"}, [second, first]),
        ({"ids": [second.stage_id]}, [second]),
        ({"ids": []}, []),
        ({"id_prefix": str(first.stage_id)}, [first]),
        ({"limit": 1, "offset": 1}, [second]),
    ):
        assert await database.get_all(**filters) == expected, filters


async def test_delete_returns_the_deleted_stage(database: StagesDatabase):
    record = await database.create(record=make_record(key="k"))

    assert await database.delete(stage_id=record.stage_id) == record
    assert await database.find(stage_id=record.stage_id) is None


@pytest.mark.parametrize(
    ("record", "refusal"),
    [
        # The order of the checks decides which refusal is given.
        (
            make_record(enabled=False, allowed_listener_ids=frozenset()),
            StageRefusal.DISABLED,
        ),
        (
            make_record(max_downloads=0, allowed_listener_ids=frozenset()),
            StageRefusal.EXHAUSTED,
        ),
        (
            make_record(allowed_listener_ids=frozenset({uuid.uuid4()})),
            StageRefusal.LISTENER_NOT_ALLOWED,
        ),
    ],
)
async def test_a_refused_reservation_counts_nothing(
    database: StagesDatabase, record: StageRecord, refusal: StageRefusal
):
    await database.create(record=record)

    stored, given = await database.reserve_download(
        stage_id=record.stage_id, listener_id=None
    )

    assert given is refusal
    assert stored.download_count == 0


async def test_reserve_confirm_and_release(database: StagesDatabase):
    record = await database.create(record=make_record(max_downloads=1))
    stage_id = record.stage_id

    reserved, refusal = await database.reserve_download(
        stage_id=stage_id, listener_id=None
    )
    assert (reserved.download_count, refusal) == (1, None)
    await database.release_download(stage_id=stage_id, reset_generation=0)
    assert (await database.find(stage_id=stage_id)).download_count == 0

    await database.reserve_download(stage_id=stage_id, listener_id=None)
    # The limit does not refuse the download that reached it.
    confirmed, refusal = await database.confirm_download(
        stage_id=stage_id, listener_id=None, reset_generation=0
    )
    assert (confirmed.download_count, refusal) == (1, None)
    assert confirmed.datetime_last_served is not None


async def test_a_refused_confirm_gives_the_download_back(database: StagesDatabase):
    record = await database.create(record=make_record())
    await database.reserve_download(stage_id=record.stage_id, listener_id=None)
    await database.update(stage_id=record.stage_id, enabled=False)

    stored, refusal = await database.confirm_download(
        stage_id=record.stage_id, listener_id=None, reset_generation=0
    )

    assert refusal is StageRefusal.DISABLED
    assert stored.download_count == 0
    assert stored.datetime_last_served is None


async def test_downloads_reserved_before_a_reset(database: StagesDatabase):
    record = await database.create(record=make_record(max_downloads=1))
    stage_id = record.stage_id
    await database.reserve_download(stage_id=stage_id, listener_id=None)
    await database.update(stage_id=stage_id, reset_download_count=True)

    # A release from before the reset gives nothing back.
    await database.release_download(stage_id=stage_id, reset_generation=0)
    assert (await database.find(stage_id=stage_id)).download_count == 0

    # A confirm from before it takes a new download.
    confirmed, refusal = await database.confirm_download(
        stage_id=stage_id, listener_id=None, reset_generation=0
    )
    assert (confirmed.download_count, refusal) == (1, None)

    # Unless none is left.
    stored, refusal = await database.confirm_download(
        stage_id=stage_id, listener_id=None, reset_generation=0
    )
    assert (stored.download_count, refusal) == (1, StageRefusal.EXHAUSTED)


async def test_concurrent_reservations_never_pass_the_limit(
    file_database: StagesDatabase,
):
    record = await file_database.create(record=make_record(max_downloads=3))

    results = await asyncio.gather(
        *(
            file_database.reserve_download(stage_id=record.stage_id, listener_id=None)
            for _ in range(20)
        )
    )

    assert sum(refusal is None for _, refusal in results) == 3
    assert (await file_database.find(stage_id=record.stage_id)).download_count == 3


async def test_a_failing_database_raises_a_database_error(
    database: StagesDatabase, engine: AsyncEngine
):
    async with engine.begin() as connection:
        await connection.execute(text("DROP TABLE stages"))

    with pytest.raises(BaseDatabaseError):
        await database.get_all()
