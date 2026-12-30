import pathlib
import sqlite3
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta, timezone
from unittest.mock import AsyncMock, Mock

import pytest
from sqlalchemy import (
    create_engine as create_sync_engine,
    event,
    update,
)
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from consortium.server.database.database_models import Base, RepositoryResourceDBModel
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
    DatabaseIntegrityError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import RepositoryResourceRecord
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
def database(engine: AsyncEngine) -> RepositoryDatabase:
    return RepositoryDatabase(session_factory=create_session_factory(engine=engine))


def _record(
    *,
    resource_id: uuid.UUID | None = None,
    name: str = "report.txt",
    description: str = "description",
    datetime_created: datetime | None = None,
    is_directory: bool = False,
    data: dict | None = None,
) -> RepositoryResourceRecord:
    return RepositoryResourceRecord(
        resource_id=resource_id or uuid.uuid4(),
        name=name,
        description=description,
        datetime_created=datetime_created or datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        is_directory=is_directory,
        data=data if data is not None else {"user_account": None},
    )


async def test_create_get_list_update_and_delete_round_trip(
    database: RepositoryDatabase,
):
    first_time = datetime(2026, 12, 1, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    second_time = datetime(2026, 12, 2, 0, 0, tzinfo=UTC)
    first = _record(name="wörker.txt", datetime_created=first_time, data={"k": [1, 2]})
    second = _record(name="folder", datetime_created=second_time, is_directory=True)

    created_first = await database.create(RepositoryName.ASSETS, first)
    created_second = await database.create(RepositoryName.ASSETS, second)

    assert created_first.resource_id == first.resource_id
    assert created_first.name == "wörker.txt"
    assert created_first.datetime_created == first_time.astimezone(UTC)
    assert created_first.datetime_created.utcoffset() == timedelta(0)
    assert created_first.data == {"k": [1, 2]}
    # Returned data is decoupled from input dicts.
    assert created_first.data is not first.data

    assert await database.find(RepositoryName.ASSETS, first.resource_id) == (
        created_first
    )
    assert await database.find(RepositoryName.ASSETS, uuid.uuid4()) is None
    assert await database.get_all(RepositoryName.ASSETS) == [
        created_first,
        created_second,
    ]

    updated = await database.update(
        RepositoryName.ASSETS,
        first.resource_id,
        name="renamed.txt",
        description="updated",
        data={"k": [3]},
    )
    assert updated is not None
    assert (updated.name, updated.description, updated.data) == (
        "renamed.txt",
        "updated",
        {"k": [3]},
    )
    assert await database.find(RepositoryName.ASSETS, first.resource_id) == (updated)

    assert await database.delete(RepositoryName.ASSETS, first.resource_id)
    assert not await database.delete(RepositoryName.ASSETS, first.resource_id)
    assert await database.get_all(RepositoryName.ASSETS) == [created_second]


async def test_repositories_are_isolated_by_name(database: RepositoryDatabase):
    shared_id = uuid.uuid4()
    asset = _record(resource_id=shared_id, name="asset.bin")
    artifact = _record(resource_id=shared_id, name="artifact.bin")

    await database.create(RepositoryName.ASSETS, asset)
    await database.create(RepositoryName.ARTIFACTS, artifact)

    assert [r.name for r in await database.get_all(RepositoryName.ASSETS)] == [
        "asset.bin"
    ]
    assert [r.name for r in await database.get_all(RepositoryName.ARTIFACTS)] == [
        "artifact.bin"
    ]
    assert await database.get_all(RepositoryName.PAYLOADS) == []

    await database.delete(RepositoryName.ASSETS, shared_id)
    assert await database.get_all(RepositoryName.ASSETS) == []
    assert [r.name for r in await database.get_all(RepositoryName.ARTIFACTS)] == [
        "artifact.bin"
    ]


async def test_duplicate_resource_id_in_same_repository_raises_integrity_error(
    database: RepositoryDatabase,
):
    record = _record()
    await database.create(RepositoryName.ASSETS, record)

    with pytest.raises(DatabaseIntegrityError) as error:
        await database.create(RepositoryName.ASSETS, record)
    assert isinstance(error.value.__cause__, IntegrityError)


async def test_non_json_serializable_data_raises_type_error(
    database: RepositoryDatabase,
):
    with pytest.raises(TypeError):
        await database.create(RepositoryName.ASSETS, _record(data={"bad": object()}))

    stored = await database.create(RepositoryName.ASSETS, _record())
    with pytest.raises(TypeError):
        await database.update(
            RepositoryName.ASSETS, stored.resource_id, data={"bad": object()}
        )
    assert await database.find(RepositoryName.ASSETS, stored.resource_id) == (stored)


async def test_update_returns_none_when_missing_or_stale(database: RepositoryDatabase):
    assert (
        await database.update(RepositoryName.ASSETS, uuid.uuid4(), name="nope") is None
    )

    session = AsyncMock(spec=AsyncSession)
    session.get.return_value = Mock()
    session.flush.side_effect = StaleDataError("deleted concurrently")
    tx = AsyncMock()
    tx.__aenter__.return_value = session
    tx.__aexit__.return_value = False
    factory = Mock()
    factory.begin.return_value = tx

    stale_db = RepositoryDatabase(session_factory=factory)
    assert (
        await stale_db.update(RepositoryName.ASSETS, uuid.uuid4(), name="nope") is None
    )


async def test_sqlalchemy_errors_wrap_as_base_database_error():
    failing_session = AsyncMock(spec=AsyncSession)
    failing_session.scalars.side_effect = SQLAlchemyError("boom")
    failing_session.get.side_effect = SQLAlchemyError("boom")
    failing_session.execute.side_effect = SQLAlchemyError("boom")
    failing_session.flush.side_effect = SQLAlchemyError("boom")

    ctx = AsyncMock()
    ctx.__aenter__.return_value = failing_session
    ctx.__aexit__.return_value = False
    factory = Mock(return_value=ctx)
    factory.begin.return_value = ctx

    db = RepositoryDatabase(session_factory=factory)
    with pytest.raises(BaseDatabaseError):
        await db.get_all(RepositoryName.ASSETS)
    with pytest.raises(BaseDatabaseError):
        await db.find(RepositoryName.ASSETS, uuid.uuid4())
    with pytest.raises(BaseDatabaseError):
        await db.create(RepositoryName.ASSETS, _record())
    with pytest.raises(BaseDatabaseError):
        await db.delete(RepositoryName.ASSETS, uuid.uuid4())


async def test_unknown_repository_name_is_rejected_before_reaching_sql(
    database: RepositoryDatabase,
):
    with pytest.raises(BaseDatabaseError):
        await database.create("bogus", _record())  # ty: ignore[invalid-argument-type]
    for repository in RepositoryName:
        assert await database.get_all(repository) == []


async def test_update_holds_sqlite_write_lock_during_read_phase(
    tmp_path: pathlib.Path,
):
    path = (tmp_path / "repository.db").as_posix()
    engine = create_engine(f"sqlite+aiosqlite:///{path}")
    other_writer = create_sync_engine(f"sqlite:///{path}", connect_args={"timeout": 0})
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        database = RepositoryDatabase(
            session_factory=create_session_factory(engine=engine)
        )
        stored = await database.create(RepositoryName.ASSETS, _record(name="original"))
        attempts: list[str] = []

        def _contend(_conn, _cursor, statement, _parameters, _context, _many):
            if attempts or "FROM repository_resources" not in statement:
                return
            try:
                with other_writer.begin() as conn:
                    conn.execute(
                        update(RepositoryResourceDBModel)
                        .where(
                            RepositoryResourceDBModel.repository
                            == RepositoryName.ASSETS,
                            RepositoryResourceDBModel.resource_id == stored.resource_id,
                        )
                        .values(description="raced")
                    )
                attempts.append("updated")
            except OperationalError as exc:
                if (
                    isinstance(exc.orig, sqlite3.OperationalError)
                    and exc.orig.sqlite_errorcode == sqlite3.SQLITE_BUSY
                ):
                    attempts.append("locked")
                else:
                    raise

        event.listen(engine.sync_engine, "after_cursor_execute", _contend)

        updated = await database.update(
            RepositoryName.ASSETS, stored.resource_id, name="renamed"
        )

        assert attempts == ["locked"]
        assert updated is not None
        assert updated.name == "renamed"
        assert updated.description == "description"
    finally:
        other_writer.dispose()
        await engine.dispose()
