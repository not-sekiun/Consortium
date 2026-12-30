import asyncio
import pathlib
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import (
    Engine,
    create_engine as create_sync_engine,
    delete,
    event,
    update,
)
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from consortium.api.models.enums import EncryptionKeyAlgorithm, EncryptionKeyKind
from consortium.framework.crypto import PipelineSpecModel
from consortium.server.database.database_models import (
    Base,
    EncryptionKeyDBModel,
    EncryptionProfileDBModel,
    EncryptionProfileKeyDBModel,
)
from consortium.server.database.encryption_database import EncryptionDatabase
from consortium.server.database.engine import create_engine, create_session_factory
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    DatabaseIntegrityError,
    DatabaseReferenceNotFoundError,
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
def database(engine: AsyncEngine) -> EncryptionDatabase:
    return EncryptionDatabase(session_factory=create_session_factory(engine=engine))


async def _create_symmetric(
    database: EncryptionDatabase, name: str = "aes", secret: bytes = b"0" * 32
):
    return await database.create_key(
        name=name,
        description="",
        kind=EncryptionKeyKind.SYMMETRIC,
        algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
        secret_material=secret,
        public_material=None,
        issuer_key_id=None,
        certificate_info=None,
        key_data={},
    )


def _spec_for(key_id: uuid.UUID) -> PipelineSpecModel:
    return PipelineSpecModel.model_validate(
        {"steps": [{"type": "aes_gcm", "key_ref": str(key_id)}]}
    )


async def test_create_key_round_trips_metadata_and_secret(
    database: EncryptionDatabase,
):
    key = await _create_symmetric(database=database, secret=b"k" * 32)

    assert key.name == "aes"
    assert key.kind == EncryptionKeyKind.SYMMETRIC
    assert key.public_material is None
    # Metadata read carries no secret; the explicit secret read does.
    assert await database.find_key(key_id=key.key_id) == key
    secret = await database.find_key_secret(key_id=key.key_id)
    assert secret is not None and secret.secret_bytes == b"k" * 32


async def test_datetimes_are_stored_as_utc(database: EncryptionDatabase):
    key = await _create_symmetric(database=database)

    assert key.datetime_created.tzinfo is not None
    assert key.datetime_created.utcoffset() == UTC.utcoffset(None)
    assert key.datetime_updated >= key.datetime_created


async def test_find_key_by_name_and_non_uuid_id(database: EncryptionDatabase):
    key = await _create_symmetric(database=database, name="named")

    assert await database.find_key_by_name(name="named") == key
    assert await database.find_key_by_name(name="absent") is None
    assert await database.find_key(key_id="not-a-uuid") is None
    assert await database.find_key(key_id=uuid.uuid4()) is None


async def test_create_key_rejects_duplicate_name(database: EncryptionDatabase):
    await _create_symmetric(database=database, name="dup")

    with pytest.raises(DatabaseIntegrityError):
        await _create_symmetric(database=database, name="dup")


async def test_get_all_keys_filters_by_kind_and_algorithm(
    database: EncryptionDatabase,
):
    sym = await _create_symmetric(database=database, name="sym")
    keypair = await database.create_key(
        name="kp",
        description="",
        kind=EncryptionKeyKind.ASYMMETRIC,
        algorithm=EncryptionKeyAlgorithm.ED25519,
        secret_material=b"p" * 32,
        public_material=b"q" * 32,
        issuer_key_id=None,
        certificate_info=None,
        key_data={},
    )

    assert await database.get_all_keys() == [sym, keypair]
    assert await database.get_all_keys(kind=EncryptionKeyKind.SYMMETRIC) == [sym]
    assert await database.get_all_keys(algorithm=EncryptionKeyAlgorithm.ED25519) == [
        keypair
    ]


async def test_update_key_changes_metadata_and_bumps_timestamp(
    database: EncryptionDatabase,
):
    key = await _create_symmetric(database=database)

    updated, changed = await database.update_key(
        key_id=key.key_id, name="renamed", description="now described"
    )

    assert changed
    assert updated is not None
    assert updated.name == "renamed"
    assert updated.description == "now described"
    assert updated.datetime_updated >= key.datetime_updated
    assert await database.update_key(key_id=key.key_id, name="renamed") == (
        updated,
        False,
    )
    assert await database.update_key(key_id=uuid.uuid4(), name="x") == (None, False)


async def test_profile_round_trips_and_lists_referenced_keys(
    database: EncryptionDatabase,
):
    key = await _create_symmetric(database=database)

    profile = await database.create_profile(
        name="prof", description="", spec=_spec_for(key.key_id), profile_data={}
    )

    assert profile.key_ids == (key.key_id,)
    assert await database.find_profile(profile_id=profile.profile_id) == profile
    assert await database.find_profile_by_name(name="prof") == profile
    assert await database.get_all_profiles() == [profile]


async def test_create_profile_referencing_missing_key_is_rejected(
    database: EncryptionDatabase,
):
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.create_profile(
            name="prof",
            description="",
            spec=_spec_for(uuid.uuid4()),
            profile_data={},
        )


async def test_create_key_with_a_missing_issuer_is_rejected(
    database: EncryptionDatabase,
):
    with pytest.raises(DatabaseReferenceNotFoundError):
        await database.create_key(
            name="leaf",
            description="",
            kind=EncryptionKeyKind.TLS_CERTIFICATE,
            algorithm=EncryptionKeyAlgorithm.TLS_ECDSA,
            secret_material=b"0" * 32,
            public_material=b"0" * 32,
            issuer_key_id=uuid.uuid4(),
            certificate_info=None,
            key_data={},
        )


async def test_delete_key_is_restricted_while_a_profile_references_it(
    database: EncryptionDatabase,
):
    key = await _create_symmetric(database=database)
    profile = await database.create_profile(
        name="prof", description="", spec=_spec_for(key.key_id), profile_data={}
    )

    assert await database.delete_key(key_id=key.key_id) == (key, False)
    # Deleting the profile cascades its join rows, freeing the key.
    assert await database.delete_profile(profile_id=profile.profile_id) == profile
    assert await database.delete_key(key_id=key.key_id) == (key, True)
    assert await database.find_key(key_id=key.key_id) is None


async def test_delete_key_reports_not_found(database: EncryptionDatabase):
    assert await database.delete_key(key_id=uuid.uuid4()) == (None, False)
    assert await database.delete_key(key_id="not-a-uuid") == (None, False)


async def test_deleting_a_ca_clears_the_issuer_of_its_leaves(
    database: EncryptionDatabase,
):
    ca = await database.create_key(
        name="ca",
        description="",
        kind=EncryptionKeyKind.TLS_CERTIFICATE,
        algorithm=EncryptionKeyAlgorithm.TLS_ECDSA,
        secret_material=b"ca-key-pem",
        public_material=b"ca-cert-pem",
        issuer_key_id=None,
        certificate_info=None,
        key_data={},
    )
    leaf = await database.create_key(
        name="leaf",
        description="",
        kind=EncryptionKeyKind.TLS_CERTIFICATE,
        algorithm=EncryptionKeyAlgorithm.TLS_ECDSA,
        secret_material=b"leaf-key-pem",
        public_material=b"leaf-cert-pem",
        issuer_key_id=ca.key_id,
        certificate_info=None,
        key_data={},
    )

    assert leaf.issuer_key_id == ca.key_id
    assert await database.delete_key(key_id=ca.key_id) == (ca, True)

    reloaded_leaf = await database.find_key(key_id=leaf.key_id)
    assert reloaded_leaf is not None
    assert reloaded_leaf.issuer_key_id is None


async def test_update_profile_replaces_referenced_keys(database: EncryptionDatabase):
    first = await _create_symmetric(database=database, name="first")
    second = await _create_symmetric(database=database, name="second")
    profile = await database.create_profile(
        name="prof", description="", spec=_spec_for(first.key_id), profile_data={}
    )

    updated, changed = await database.update_profile(
        profile_id=profile.profile_id, spec=_spec_for(second.key_id)
    )

    assert changed
    assert updated is not None
    assert updated.key_ids == (second.key_id,)
    # The first key is no longer referenced and can be deleted; the second cannot.
    assert await database.delete_key(key_id=first.key_id) == (first, True)
    assert await database.delete_key(key_id=second.key_id) == (second, False)


async def test_find_profile_with_key_secrets_loads_every_referenced_key(
    database: EncryptionDatabase,
):
    key = await _create_symmetric(database=database, secret=b"s" * 32)
    profile = await database.create_profile(
        name="prof", description="", spec=_spec_for(key.key_id), profile_data={}
    )

    loaded = await database.find_profile_with_key_secrets(profile_id=profile.profile_id)

    assert loaded is not None
    loaded_profile, secrets = loaded
    assert loaded_profile == profile
    assert secrets[str(key.key_id)].secret_bytes == b"s" * 32
    assert await database.find_profile_with_key_secrets(profile_id=uuid.uuid4()) is None


# --- lists -----------------------------------------------------------------------

_FIRST = uuid.UUID("3fa80000-0000-4000-8000-000000000000")
_TIE_LOW = uuid.UUID("3fa81000-0000-4000-8000-000000000001")
_TIE_HIGH = uuid.UUID("3fb00000-0000-4000-8000-000000000002")
_LAST = uuid.UUID("f0000000-0000-4000-8000-000000000003")
_ALL = [_FIRST, _TIE_LOW, _TIE_HIGH, _LAST]


# Inserted directly, as the database creates the IDs and times itself.
@pytest.fixture
async def stored_items(engine: AsyncEngine) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    async with AsyncSession(engine) as session, session.begin():
        for item_id, name, description, minute in (
            (_LAST, "alpha", "", 2),
            (_TIE_HIGH, "Delta_1", "", 1),
            (_TIE_LOW, "charlie", "Main listener", 1),
            (_FIRST, "Bravo", "rotated 100%", 0),
        ):
            created = start + timedelta(minutes=minute)
            session.add(
                EncryptionKeyDBModel(
                    key_id=item_id,
                    name=name,
                    description=description,
                    kind=EncryptionKeyKind.SYMMETRIC,
                    algorithm=EncryptionKeyAlgorithm.AES_256_GCM,
                    secret_material=b"hidden",
                    key_data={"note": "in-data"},
                    datetime_created=created,
                    datetime_updated=created,
                )
            )
            session.add(
                EncryptionProfileDBModel(
                    profile_id=item_id,
                    name=name,
                    description=description,
                    spec={"steps": [{"type": "hex"}]},
                    profile_data={"note": "in-data"},
                    datetime_created=created,
                    datetime_updated=created,
                )
            )


@pytest.mark.parametrize(
    ("filters", "expected"),
    [
        ({}, _ALL),
        ({"sort": "-datetime_created"}, _ALL[::-1]),
        ({"sort": "name"}, [_LAST, _FIRST, _TIE_LOW, _TIE_HIGH]),
        ({"sort": "-name"}, [_TIE_HIGH, _TIE_LOW, _FIRST, _LAST]),
        ({"ids": [_LAST, _FIRST]}, [_FIRST, _LAST]),
        ({"ids": []}, []),
        ({"id_prefix": "3FA8"}, [_FIRST, _TIE_LOW]),
        ({"search": "BRAVO"}, [_FIRST]),
        ({"search": "listener"}, [_TIE_LOW]),
        ({"search": "%"}, [_FIRST]),
        ({"search": "_"}, [_TIE_HIGH]),
        ({"search": "in-data"}, []),
        ({"limit": 2, "offset": 1}, [_TIE_LOW, _TIE_HIGH]),
        ({"search": "a", "sort": "name", "limit": 1, "offset": 1}, [_FIRST]),
    ],
)
async def test_lists_are_searched_sorted_and_paged(
    database: EncryptionDatabase, stored_items: None, filters, expected
):
    keys = await database.get_all_keys(**filters)
    profiles = await database.get_all_profiles(**filters)

    assert [key.key_id for key in keys] == expected
    assert [profile.profile_id for profile in profiles] == expected


# --- concurrent writers --------------------------------------------------------


@pytest.fixture
async def file_engine(tmp_path: pathlib.Path) -> AsyncIterator[AsyncEngine]:
    # The in-memory database has a single connection, so only a file can have two writers.
    path = (tmp_path / "encryption.db").as_posix()
    engine = create_engine(f"sqlite+aiosqlite:///{path}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()


async def test_concurrent_updates_all_succeed(file_engine: AsyncEngine):
    database = EncryptionDatabase(
        session_factory=create_session_factory(engine=file_engine)
    )
    keys = [await _create_symmetric(database, name=f"k{i}") for i in range(10)]
    profiles = [
        await database.create_profile(
            name=f"p{i}", description="", spec=_spec_for(key.key_id), profile_data={}
        )
        for i, key in enumerate(keys)
    ]

    updated = await asyncio.gather(
        *(database.update_key(key_id=key.key_id, description="new") for key in keys),
        *(
            database.update_profile(
                profile_id=profile.profile_id,
                description="new",
                spec=_spec_for(keys[0].key_id),
            )
            for profile in profiles
        ),
    )

    assert [item is not None and item.description for item, _ in updated] == [
        "new"
    ] * 20


@pytest.fixture
def other_writer(tmp_path: pathlib.Path, file_engine: AsyncEngine):
    path = (tmp_path / "encryption.db").as_posix()
    engine = create_sync_engine(f"sqlite:///{path}", connect_args={"timeout": 0})
    yield engine
    engine.dispose()


def _run_once_after_select(
    engine: AsyncEngine, table: str, action: Callable[[], None]
) -> None:
    # Runs `action` right after the first SELECT from `table`, which is where another
    # writer can get in between two statements.
    pending = [action]

    def _after_execute(_conn, _cursor, statement, _parameters, _context, _many):
        if pending and statement.startswith("SELECT") and f"FROM {table}" in statement:
            pending.pop()()

    event.listen(engine.sync_engine, "after_cursor_execute", _after_execute)


async def _create_profile(database: EncryptionDatabase, key_id: uuid.UUID) -> None:
    await database.create_profile(
        name="new", description="", spec=_spec_for(key_id), profile_data={}
    )


async def _update_profile(database: EncryptionDatabase, key_id: uuid.UUID) -> None:
    profile = await database.find_profile_by_name(name="existing")
    assert profile is not None
    await database.update_profile(profile_id=profile.profile_id, spec=_spec_for(key_id))


async def _create_issued_key(database: EncryptionDatabase, key_id: uuid.UUID) -> None:
    await database.create_key(
        name="leaf",
        description="",
        kind=EncryptionKeyKind.TLS_CERTIFICATE,
        algorithm=EncryptionKeyAlgorithm.TLS_ECDSA,
        secret_material=b"secret",
        public_material=b"certificate",
        issuer_key_id=key_id,
        certificate_info=None,
        key_data={},
    )


@pytest.mark.parametrize(
    "write", [_create_profile, _update_profile, _create_issued_key]
)
async def test_a_key_cannot_be_deleted_between_its_check_and_the_write(
    file_engine: AsyncEngine,
    other_writer: Engine,
    write: Callable[[EncryptionDatabase, uuid.UUID], Awaitable[None]],
):
    database = EncryptionDatabase(
        session_factory=create_session_factory(engine=file_engine)
    )
    other = await _create_symmetric(database, name="other")
    await database.create_profile(
        name="existing", description="", spec=_spec_for(other.key_id), profile_data={}
    )
    key = await _create_symmetric(database, name="contested")
    blocked = []

    def _delete_key() -> None:
        try:
            with other_writer.begin() as conn:
                conn.execute(
                    delete(EncryptionKeyDBModel).where(
                        EncryptionKeyDBModel.key_id == key.key_id
                    )
                )
        except OperationalError:
            blocked.append(True)

    _run_once_after_select(
        engine=file_engine, table="encryption_keys", action=_delete_key
    )
    await write(database, key.key_id)

    assert blocked == [True]
    assert await database.find_key(key_id=key.key_id) is not None


async def test_profile_and_secrets_match_when_the_key_is_rotated_meanwhile(
    file_engine: AsyncEngine, other_writer: Engine
):
    database = EncryptionDatabase(
        session_factory=create_session_factory(engine=file_engine)
    )
    old = await _create_symmetric(database, name="old", secret=b"o" * 32)
    new = await _create_symmetric(database, name="new", secret=b"n" * 32)
    profile = await database.create_profile(
        name="prof", description="", spec=_spec_for(old.key_id), profile_data={}
    )

    def _rotate() -> None:
        with other_writer.begin() as conn:
            conn.execute(
                update(EncryptionProfileDBModel).values(
                    spec=_spec_for(new.key_id).model_dump(mode="json")
                )
            )
            conn.execute(update(EncryptionProfileKeyDBModel).values(key_id=new.key_id))
            conn.execute(
                delete(EncryptionKeyDBModel).where(
                    EncryptionKeyDBModel.key_id == old.key_id
                )
            )

    _run_once_after_select(
        engine=file_engine,
        table="encryption_profiles",
        action=_rotate,
    )
    loaded = await database.find_profile_with_key_secrets(profile_id=profile.profile_id)

    assert loaded is not None
    read_profile, secrets = loaded
    assert set(secrets) == {str(key_id) for key_id in read_profile.key_ids}
    assert await database.find_key(key_id=old.key_id) is None
