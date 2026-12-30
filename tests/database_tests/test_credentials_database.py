import asyncio
import hashlib
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import JsonValue
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.api.models.enums import CredentialStatus, CredentialType
from consortium.framework.objects.credential_objects import CredentialAgentReference
from consortium.server.database.credentials_database import (
    CredentialsDatabase,
    CredentialWrite,
)
from consortium.server.database.database_models import (
    CredentialDBModel,
    CredentialSightingDBModel,
)
from consortium.server.database.engine import (
    create_session_factory,
    initialize_database,
)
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
def database(engine: AsyncEngine) -> CredentialsDatabase:
    return CredentialsDatabase(session_factory=create_session_factory(engine=engine))


# In a file, where unlike in memory several connections write at the same time.
@pytest.fixture
async def file_database(tmp_path: Path) -> AsyncIterator[CredentialsDatabase]:
    engine = await initialize_database(
        connection_string=f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    )
    try:
        yield CredentialsDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()


def make_write(
    secret: str = "hunter2",
    secret_type: CredentialType = CredentialType.PASSWORD,
    realm: str | None = "CORP",
    username: str | None = "admin",
    status: CredentialStatus = CredentialStatus.UNVERIFIED,
    description: str = "",
    tags: tuple[str, ...] = (),
    credential_data: dict[str, JsonValue] | None = None,
    agent: CredentialAgentReference | None = None,
    task_id: uuid.UUID | None = None,
    artifact_id: uuid.UUID | None = None,
    host: str | None = None,
    origin: str = "",
) -> CredentialWrite:
    return CredentialWrite(
        realm=realm,
        username=username,
        secret_type=secret_type,
        secret=secret,
        secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(),
        secret_length=len(secret),
        status=status,
        description=description,
        tags=tags,
        credential_data=credential_data or {},
        agent=agent,
        task_id=task_id,
        artifact_id=artifact_id,
        host=host,
        origin=origin,
    )


async def _count_sightings(engine: AsyncEngine, credential_id: uuid.UUID) -> int:
    async with AsyncSession(engine) as session:
        count = await session.scalar(
            select(func.count())
            .select_from(CredentialSightingDBModel)
            .where(CredentialSightingDBModel.credential_id == credential_id)
        )
        return int(count or 0)


def test_a_write_does_not_show_the_secret_or_what_can_guess_it():
    write = make_write()

    assert write.secret not in repr(write)
    assert write.secret_hash not in repr(write)
    assert "secret_hash" not in repr(write)
    assert "chars" not in repr(write)


async def test_create_round_trips_metadata_and_secret(database: CredentialsDatabase):
    data: dict[str, JsonValue] = {"source": "lsass", "nested": [1, 2]}
    credential, created = await database.upsert(
        write=make_write(
            description="domain admin", tags=("b", "a"), credential_data=data
        )
    )
    assert created is True
    assert credential.realm == "CORP"
    assert credential.username == "admin"
    assert credential.secret_type == CredentialType.PASSWORD
    assert credential.secret_hash == hashlib.sha256(b"hunter2").hexdigest()
    assert credential.secret_length == 7
    assert credential.description == "domain admin"
    assert credential.credential_data == data
    assert credential.sighting_count == 0
    assert credential.datetime_first_seen.utcoffset() == timedelta(0)
    # The metadata snapshot carries no raw secret attribute at all.
    assert not hasattr(credential, "secret")

    secret = await database.find_secret(credential_id=credential.credential_id)
    assert secret is not None
    assert secret.secret == "hunter2"
    assert secret.secret_hash == credential.secret_hash
    assert secret.secret_length == credential.secret_length


async def test_whitespace_in_secret_is_preserved(database: CredentialsDatabase):
    _, _ = await database.upsert(write=make_write(secret="  spaced  "))
    stored, _ = await database.upsert(write=make_write(secret="  spaced  "))
    secret = await database.find_secret(credential_id=stored.credential_id)
    assert secret is not None
    assert secret.secret == "  spaced  "


async def test_same_identity_deduplicates(database: CredentialsDatabase):
    first, first_created = await database.upsert(write=make_write())
    second, second_created = await database.upsert(write=make_write())
    assert first_created is True
    assert second_created is False
    assert first.credential_id == second.credential_id
    all_credentials = await database.get_all()
    assert len(all_credentials) == 1


async def test_null_realm_and_username_deduplicate(database: CredentialsDatabase):
    first, _ = await database.upsert(write=make_write(realm=None, username=None))
    second, created = await database.upsert(write=make_write(realm=None, username=None))
    assert created is False
    assert first.credential_id == second.credential_id


async def test_username_case_is_distinct(database: CredentialsDatabase):
    lower, _ = await database.upsert(write=make_write(username="admin"))
    upper, created = await database.upsert(write=make_write(username="Admin"))
    assert created is True
    assert lower.credential_id != upper.credential_id


async def test_different_secret_is_a_distinct_credential(
    database: CredentialsDatabase,
):
    one, _ = await database.upsert(write=make_write(secret="a"))
    two, created = await database.upsert(write=make_write(secret="b"))
    assert created is True
    assert one.credential_id != two.credential_id


async def test_merge_unions_tags_and_fills_empty_description_only(
    database: CredentialsDatabase,
):
    await database.upsert(write=make_write(description="first", tags=("alpha",)))
    merged, created = await database.upsert(
        write=make_write(
            description="second",
            tags=("beta",),
            credential_data={"k": "v"},
        )
    )
    assert created is False
    assert merged.tags == ("alpha", "beta")
    # An existing description is authoritative and never overwritten by a re-harvest.
    assert merged.description == "first"
    assert merged.credential_data == {"k": "v"}


async def test_merge_does_not_change_status(database: CredentialsDatabase):
    await database.upsert(write=make_write(status=CredentialStatus.VALID))
    merged, _ = await database.upsert(write=make_write(status=CredentialStatus.INVALID))
    assert merged.status == CredentialStatus.VALID


async def test_merge_fills_only_missing_data_keys(database: CredentialsDatabase):
    await database.upsert(write=make_write(credential_data={"shared": "old"}))
    merged, _ = await database.upsert(
        write=make_write(credential_data={"shared": "new", "extra": "added"})
    )
    assert merged.credential_data == {"shared": "old", "extra": "added"}


async def test_provenance_records_sightings(
    database: CredentialsDatabase, engine: AsyncEngine
):
    agent = CredentialAgentReference(
        agent_id=uuid.uuid4(), name="RUBY ORION", agent_type="beacon"
    )
    credential, _ = await database.upsert(
        write=make_write(agent=agent, host="DC01", origin="secretsdump")
    )
    assert credential.sighting_count == 1
    assert await _count_sightings(engine, credential.credential_id) == 1

    sightings = await database.get_sightings(credential_id=credential.credential_id)
    assert sightings is not None
    assert sightings[0].agent is not None
    assert sightings[0].agent.name == "RUBY ORION"
    assert sightings[0].host == "DC01"
    assert sightings[0].origin == "secretsdump"


async def test_identical_source_updates_last_seen_without_bumping_count(
    database: CredentialsDatabase, engine: AsyncEngine
):
    write = make_write(host="DC01", origin="secretsdump")
    credential, _ = await database.upsert(write=write)
    before = await database.get_sightings(credential_id=credential.credential_id)
    await asyncio.sleep(0.05)
    again, _ = await database.upsert(write=write)
    after = await database.get_sightings(credential_id=credential.credential_id)
    assert again.sighting_count == 1
    assert await _count_sightings(engine, credential.credential_id) == 1
    assert before and after
    assert after[0].datetime_first_seen == before[0].datetime_first_seen
    assert after[0].datetime_last_seen > before[0].datetime_last_seen


async def test_distinct_source_increments_count(
    database: CredentialsDatabase, engine: AsyncEngine
):
    credential, _ = await database.upsert(write=make_write(host="DC01"))
    bumped, _ = await database.upsert(write=make_write(host="DC02"))
    assert bumped.sighting_count == 2
    assert await _count_sightings(engine, credential.credential_id) == 2


async def test_manual_credential_has_no_sightings(database: CredentialsDatabase):
    credential, _ = await database.upsert(write=make_write())
    assert credential.sighting_count == 0
    sightings = await database.get_sightings(credential_id=credential.credential_id)
    assert sightings == []


async def test_delete_cascades_sightings(
    database: CredentialsDatabase, engine: AsyncEngine
):
    credential, _ = await database.upsert(write=make_write(host="DC01"))
    deleted = await database.delete(credential_id=credential.credential_id)
    assert deleted is not None
    assert deleted.credential_id == credential.credential_id
    assert await database.find(credential_id=credential.credential_id) is None
    assert await _count_sightings(engine, credential.credential_id) == 0


async def test_delete_missing_returns_none(database: CredentialsDatabase):
    assert await database.delete(credential_id=uuid.uuid4()) is None


async def test_get_sightings_missing_returns_none(database: CredentialsDatabase):
    assert await database.get_sightings(credential_id=uuid.uuid4()) is None


async def test_upsert_many_dedups_within_batch_and_against_existing(
    database: CredentialsDatabase,
):
    await database.upsert(write=make_write(username="existing"))
    created_count, merged_count, credentials = await database.upsert_many(
        writes=[
            make_write(username="a", host="H1"),
            make_write(username="a", host="H2"),
            make_write(username="existing", host="H3"),
            make_write(username="b"),
        ]
    )
    assert created_count == 2
    assert merged_count == 2
    # Unique affected credentials, in first-seen order: a, existing, b.
    assert [credential.username for credential in credentials] == ["a", "existing", "b"]
    affected_a = next(c for c in credentials if c.username == "a")
    assert affected_a.sighting_count == 2


async def test_failed_batch_stores_nothing(
    database: CredentialsDatabase, engine: AsyncEngine
):
    existing, _ = await database.upsert(write=make_write(username="existing"))
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "CREATE TRIGGER reject BEFORE INSERT ON credentials "
                "WHEN NEW.username = 'rejected' "
                "BEGIN SELECT RAISE(ABORT, 'rejected'); END"
            )
        )
    with pytest.raises(BaseDatabaseError):
        await database.upsert_many(
            writes=[
                make_write(username="a", host="H1"),
                make_write(username="existing", host="H1", tags=("new",)),
                make_write(username="rejected"),
            ]
        )
    assert await database.get_all() == [existing]
    assert await _count_sightings(engine, existing.credential_id) == 0


async def test_concurrent_merges_keep_every_change(file_database: CredentialsDatabase):
    names = {f"n{index}" for index in range(20)}
    results = await asyncio.gather(
        *(
            file_database.upsert(
                write=make_write(host=name, tags=(name,), credential_data={name: 1})
            )
            for name in names
        )
    )
    assert [created for _, created in results].count(True) == 1
    (credential,) = await file_database.get_all()
    sightings = await file_database.get_sightings(
        credential_id=credential.credential_id
    )
    assert sightings is not None
    assert {sighting.host for sighting in sightings} == names
    assert credential.sighting_count == len(names)
    assert set(credential.tags) == names
    assert set(credential.credential_data) == names


async def test_concurrent_updates_and_delete_leave_nothing_behind(
    file_database: CredentialsDatabase,
):
    # Each update either comes before the delete or finds no credential. A few rounds, as
    # which one a round exercises is up to the scheduler.
    for _ in range(5):
        credential, _ = await file_database.upsert(write=make_write())
        credential_id = credential.credential_id
        *updates, deleted = await asyncio.gather(
            *(
                file_database.update(
                    credential_id=credential_id, description=f"d{index}"
                )
                for index in range(8)
            ),
            file_database.delete(credential_id=credential_id),
        )
        assert deleted is not None
        for updated, changed in updates:
            assert changed is (updated is not None)
        assert await file_database.find(credential_id=credential_id) is None


async def test_get_all_filters_and_pagination(database: CredentialsDatabase):
    agent = CredentialAgentReference(
        agent_id=uuid.uuid4(), name="JADE LYRA", agent_type="beacon"
    )
    artifact_id = uuid.uuid4()
    await database.upsert(
        write=make_write(
            username="alice",
            realm="CORP",
            status=CredentialStatus.VALID,
            tags=("prod",),
            agent=agent,
        )
    )
    await database.upsert(
        write=make_write(
            username="bob",
            realm="CORP",
            secret_type=CredentialType.NTLM_HASH,
            status=CredentialStatus.UNVERIFIED,
            tags=("dev",),
            artifact_id=artifact_id,
        )
    )
    await database.upsert(write=make_write(username="carol", realm="OTHER"))

    assert len(await database.get_all()) == 3
    assert [c.username for c in await database.get_all(realm="CORP")] == [
        "alice",
        "bob",
    ]
    assert [c.username for c in await database.get_all(username="carol")] == ["carol"]
    assert [
        c.username for c in await database.get_all(secret_type=CredentialType.NTLM_HASH)
    ] == ["bob"]
    assert [
        c.username for c in await database.get_all(status=CredentialStatus.VALID)
    ] == ["alice"]
    assert [c.username for c in await database.get_all(tag="dev")] == ["bob"]
    assert [c.username for c in await database.get_all(agent_id=agent.agent_id)] == [
        "alice"
    ]
    assert [c.username for c in await database.get_all(artifact_id=artifact_id)] == [
        "bob"
    ]

    # Deterministic oldest-first order with offset/limit.
    page = await database.get_all(limit=2, offset=1)
    assert [c.username for c in page] == ["bob", "carol"]
    tag_page = await database.get_all(tag="prod", limit=1)
    assert [c.username for c in tag_page] == ["alice"]


async def test_update_reports_changed_flag(database: CredentialsDatabase):
    credential, _ = await database.upsert(write=make_write())
    updated, changed = await database.update(
        credential_id=credential.credential_id,
        status=CredentialStatus.VALID,
        description="cracked",
        tags=["x"],
        credential_data={"note": "ok"},
    )
    assert changed is True
    assert updated is not None
    assert updated.status == CredentialStatus.VALID
    assert updated.description == "cracked"
    assert updated.tags == ("x",)
    assert updated.datetime_updated >= credential.datetime_updated

    same, changed_again = await database.update(
        credential_id=credential.credential_id,
        status=CredentialStatus.VALID,
        description="cracked",
        tags=["x"],
        credential_data={"note": "ok"},
    )
    assert changed_again is False
    assert same is not None


async def test_update_missing_returns_none(database: CredentialsDatabase):
    credential, changed = await database.update(
        credential_id=uuid.uuid4(), status=CredentialStatus.VALID
    )
    assert credential is None
    assert changed is False


_FIRST = uuid.UUID("3fa80000-0000-4000-8000-000000000000")
_TIE_LOW = uuid.UUID("3fa81000-0000-4000-8000-000000000001")
_TIE_HIGH = uuid.UUID("3fa90000-0000-4000-8000-000000000002")
_LAST = uuid.UUID("f0000000-0000-4000-8000-000000000003")
_ALL = [_FIRST, _TIE_LOW, _TIE_HIGH, _LAST]


# Inserted directly, as `upsert` takes the IDs and times itself.
@pytest.fixture
async def stored_credentials(
    database: CredentialsDatabase, engine: AsyncEngine
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSession(engine) as session, session.begin():
        for credential_id, realm, username, description, tag, first, last in (
            (_LAST, "dc01", None, "", "prod", 2, 4),
            (_TIE_HIGH, "lab_net", "alice", "", "prod", 1, 3),
            (_TIE_LOW, None, None, "Domain admin", "dev", 1, 3),
            (_FIRST, "CORP", "Bob", "backup 100%", "prod", 0, 5),
        ):
            secret = f"Sup3rSecret-{credential_id}"
            session.add(
                CredentialDBModel(
                    credential_id=credential_id,
                    realm=realm,
                    realm_key=realm or "",
                    username=username,
                    username_key=username or "",
                    secret_type=CredentialType.PASSWORD,
                    secret_hash=hashlib.sha256(secret.encode("utf-8")).hexdigest(),
                    secret=secret,
                    secret_length=len(secret),
                    status=CredentialStatus.UNVERIFIED,
                    description=description,
                    tags=[tag],
                    credential_data={"note": "in-data"},
                    sighting_count=0,
                    datetime_first_seen=start + timedelta(minutes=first),
                    datetime_last_seen=start + timedelta(minutes=last),
                    datetime_updated=start + timedelta(minutes=last),
                )
            )


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, _ALL),
        ({"sort": "datetime_first_seen"}, _ALL),
        ({"sort": "-datetime_first_seen"}, _ALL[::-1]),
        ({"sort": "datetime_last_seen"}, [_TIE_LOW, _TIE_HIGH, _LAST, _FIRST]),
        ({"sort": "-datetime_last_seen"}, [_FIRST, _LAST, _TIE_HIGH, _TIE_LOW]),
        # Credentials without a username come first, and case is ignored.
        ({"sort": "username"}, [_TIE_LOW, _LAST, _TIE_HIGH, _FIRST]),
        ({"sort": "-username"}, [_FIRST, _TIE_HIGH, _LAST, _TIE_LOW]),
        ({"ids": [_LAST, _FIRST]}, [_FIRST, _LAST]),
        ({"ids": []}, []),
        ({"id_prefix": "3FA8"}, [_FIRST, _TIE_LOW]),
        ({"id_prefix": "xyz"}, []),
        # The realm, the username and the description.
        ({"search": "corp"}, [_FIRST]),
        ({"search": "ALI"}, [_TIE_HIGH]),
        ({"search": "domain"}, [_TIE_LOW]),
        ({"search": "b"}, [_FIRST, _TIE_HIGH]),
        ({"search": "%"}, [_FIRST]),
        ({"search": "_"}, [_TIE_HIGH]),
        ({"search": "corp\ud800"}, []),
        # Neither the secret, the tags nor the data.
        ({"search": "Sup3rSecret"}, []),
        ({"search": hashlib.sha256(f"Sup3rSecret-{_FIRST}".encode()).hexdigest()}, []),
        ({"search": "prod"}, []),
        ({"search": "in-data"}, []),
        ({"limit": 2, "offset": 1}, [_TIE_LOW, _TIE_HIGH]),
        ({"offset": 3}, [_LAST]),
        # The page is taken after the tag filter.
        ({"tag": "prod", "limit": 2}, [_FIRST, _TIE_HIGH]),
        ({"tag": "prod", "offset": 1}, [_TIE_HIGH, _LAST]),
        ({"tag": "prod", "sort": "username", "limit": 1, "offset": 1}, [_TIE_HIGH]),
        (
            {"tag": "prod", "ids": [_TIE_LOW, _TIE_HIGH, _LAST], "search": "_"},
            [_TIE_HIGH],
        ),
        ({"tag": "prod", "ids": []}, []),
    ],
)
async def test_get_all_searches_sorts_and_pages(
    database: CredentialsDatabase, stored_credentials: None, filters, expected
):
    credentials = await database.get_all(**filters)

    assert [credential.credential_id for credential in credentials] == expected
