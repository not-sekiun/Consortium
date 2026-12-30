import json
import uuid
from collections.abc import AsyncIterator
from unittest.mock import MagicMock

import pytest
from pydantic import TypeAdapter
from pydantic_core import to_json

from consortium.api.models.credential_models import CredentialModel
from consortium.api.models.enums import CredentialStatus, CredentialType, EventType
from consortium.framework.objects.credential_objects import CredentialInput
from consortium.framework.service_exceptions import (
    AgentNotFoundError,
    CredentialNotFoundError,
    CredentialsDatabaseError,
    EmptyCredentialSecretError,
    InvalidCredentialFieldError,
)
from consortium.framework.service_exceptions.collection_service_exceptions import (
    InvalidPageError,
)
from consortium.server.api.mappers import credential_to_model
from consortium.server.database.credentials_database import CredentialsDatabase
from consortium.server.database.engine import create_session_factory
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.services.credentials_service import CredentialsService
from tests.database_helpers import create_in_memory_test_engine
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio

_SECRET = "P@ssw0rd!"


@pytest.fixture
async def credentials_database() -> AsyncIterator[CredentialsDatabase]:
    engine = await create_in_memory_test_engine()
    try:
        yield CredentialsDatabase(session_factory=create_session_factory(engine=engine))
    finally:
        await engine.dispose()


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def agents_service() -> MagicMock:
    service = MagicMock(spec=["get"])
    agent_id = uuid.uuid4()
    agent = MagicMock(agent_id=agent_id)
    agent.name = "RUBY ORION"
    agent.agent_type = "beacon"
    service.get.return_value = agent
    service._agent_id = agent_id
    return service


@pytest.fixture
def service(
    events_service: RecordingEventsService,
    credentials_database: CredentialsDatabase,
    agents_service: MagicMock,
) -> CredentialsService:
    return CredentialsService(
        events_service=events_service,
        credentials_database=credentials_database,
        agents_service=agents_service,
    )


def _no_secret_leaked(events_service: RecordingEventsService) -> bool:
    return all(
        _SECRET not in event.message and _SECRET not in json.dumps(event.data)
        for event in events_service.events
    )


async def test_create_new_emits_created_event_without_secret(
    service: CredentialsService, events_service: RecordingEventsService
):
    result = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        username="admin",
        realm="CORP",
        description="da",
    )
    await flush_background_tasks()
    assert result.created is True
    assert result.credential.username == "admin"
    assert result.credential.secret_length == len(_SECRET)

    created = events_service.events_of_type(EventType.CREDENTIAL_CREATED)
    assert len(created) == 1
    assert created[0].data == result.credential.to_json()
    assert _no_secret_leaked(events_service)
    # A weak secret can be guessed from its hash and length.
    assert not {"secret", "secret_hash", "secret_length"} & created[0].data.keys()


async def test_create_merges_and_emits_updated_event(
    service: CredentialsService, events_service: RecordingEventsService
):
    await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        username="admin",
        tags=["alpha"],
    )
    result = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        username="admin",
        tags=["beta"],
    )
    await flush_background_tasks()
    assert result.created is False
    assert result.credential.tags == ("alpha", "beta")
    assert [event.event_type for event in events_service.events] == [
        EventType.CREDENTIAL_CREATED,
        EventType.CREDENTIAL_UPDATED,
    ]
    assert _no_secret_leaked(events_service)


async def test_secret_whitespace_preserved_and_retrievable(
    service: CredentialsService,
):
    result = await service.create(
        secret="  spaced  ", secret_type=CredentialType.PASSWORD
    )
    secret = await service.get_secret(credential_id=result.credential.credential_id)
    assert secret.secret == "  spaced  "
    # The redacting repr never prints the plaintext.
    assert "spaced" not in repr(secret)
    assert "<redacted>" in repr(secret)
    # A weak secret can be guessed from its hash and length.
    for shown in (repr(secret), repr(result.credential)):
        assert secret.secret_hash not in shown
        assert "secret_hash" not in shown
        assert "secret_length" not in shown


async def test_create_resolves_agent_and_records_sighting(
    service: CredentialsService, agents_service: MagicMock
):
    result = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        username="admin",
        agent_id=agents_service._agent_id,
        host="DC01",
        origin="secretsdump",
    )
    agents_service.get.assert_called_once()
    sightings = await service.get_sightings(
        credential_id=result.credential.credential_id
    )
    assert len(sightings) == 1
    assert sightings[0].agent is not None
    assert sightings[0].agent.name == "RUBY ORION"
    assert sightings[0].host == "DC01"


async def test_create_unknown_agent_raises(
    service: CredentialsService, agents_service: MagicMock
):
    agents_service.get.side_effect = AgentNotFoundError(agent_id="missing")
    with pytest.raises(AgentNotFoundError):
        await service.create(
            secret=_SECRET,
            secret_type=CredentialType.PASSWORD,
            agent_id=uuid.uuid4(),
        )
    assert await service.get_all() == []


async def test_create_accepts_arbitrary_task_and_artifact_ids(
    service: CredentialsService,
):
    task_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    result = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        task_id=task_id,
        artifact_id=artifact_id,
    )
    sightings = await service.get_sightings(
        credential_id=result.credential.credential_id
    )
    assert sightings[0].task_id == task_id
    assert sightings[0].artifact_id == artifact_id


async def test_create_empty_secret_raises(service: CredentialsService):
    with pytest.raises(EmptyCredentialSecretError):
        await service.create(secret="", secret_type=CredentialType.PASSWORD)


@pytest.mark.parametrize(
    ("field", "kwargs"),
    [
        ("secret_nul", {"secret": "a\x00b"}),
        ("realm_control", {"secret": _SECRET, "realm": "bad\x01realm"}),
        ("realm_long", {"secret": _SECRET, "realm": "x" * 256}),
        ("tag_long", {"secret": _SECRET, "tags": ["x" * 65]}),
        ("origin_long", {"secret": _SECRET, "origin": "x" * 129}),
        ("bad_task_id", {"secret": _SECRET, "task_id": "not-a-uuid"}),
    ],
)
async def test_create_invalid_field_raises(
    service: CredentialsService, field: str, kwargs: dict
):
    with pytest.raises(InvalidCredentialFieldError):
        await service.create(secret_type=CredentialType.PASSWORD, **kwargs)
    assert await service.get_all() == []


async def test_create_many_is_all_or_nothing(service: CredentialsService):
    with pytest.raises(EmptyCredentialSecretError):
        await service.create_many(
            items=[
                CredentialInput(secret="ok", secret_type=CredentialType.PASSWORD),
                CredentialInput(secret="", secret_type=CredentialType.PASSWORD),
            ]
        )
    assert await service.get_all() == []


async def test_create_many_dedups_and_emits_one_event(
    service: CredentialsService, events_service: RecordingEventsService
):
    result = await service.create_many(
        items=[
            CredentialInput(
                secret="s1",
                secret_type=CredentialType.PASSWORD,
                username="a",
                host="H1",
            ),
            CredentialInput(
                secret="s1",
                secret_type=CredentialType.PASSWORD,
                username="a",
                host="H2",
            ),
            CredentialInput(
                secret="s2", secret_type=CredentialType.NTLM_HASH, username="b"
            ),
        ]
    )
    await flush_background_tasks()
    assert result.created_count == 2
    assert result.merged_count == 1
    assert len(result.credentials) == 2
    # The summary is the only event: none is emitted for each credential.
    (ingested,) = events_service.events
    assert ingested.event_type == EventType.CREDENTIALS_BULK_INGESTED
    assert ingested.data == {
        "created_count": 2,
        "merged_count": 1,
        "total_count": 2,
    }


async def test_create_many_empty_is_a_noop(
    service: CredentialsService, events_service: RecordingEventsService
):
    result = await service.create_many(items=[])
    await flush_background_tasks()
    assert result.created_count == 0
    assert result.credentials == ()
    assert events_service.events == []


async def test_get_raises_when_missing(service: CredentialsService):
    with pytest.raises(CredentialNotFoundError):
        await service.get(credential_id=uuid.uuid4())
    with pytest.raises(CredentialNotFoundError):
        await service.get(credential_id="not-a-uuid")


async def test_find_returns_none_for_unknown(service: CredentialsService):
    assert await service.find(credential_id="not-a-uuid") is None
    assert await service.find(credential_id=uuid.uuid4()) is None


async def test_cross_account_reuse_correlates_by_secret_hash(
    service: CredentialsService,
):
    alice = await service.create(
        secret="reused", secret_type=CredentialType.PASSWORD, username="alice"
    )
    await service.create(
        secret="reused", secret_type=CredentialType.PASSWORD, username="bob"
    )
    await service.create(
        secret="unique", secret_type=CredentialType.PASSWORD, username="carol"
    )
    shared_hash = alice.credential.secret_hash
    matches = await service.get_all(secret_hash=shared_hash)
    assert {credential.username for credential in matches} == {"alice", "bob"}


@pytest.mark.parametrize("page", [{"limit": 0}, {"limit": -1}, {"offset": -1}])
async def test_get_all_rejects_a_page_below_its_minimum(
    service: CredentialsService, page
):
    with pytest.raises(InvalidPageError):
        await service.get_all(**page)


async def test_get_all_takes_ids_as_text_and_leaves_out_what_is_no_uuid(
    service: CredentialsService,
):
    created = await service.create(secret=_SECRET, secret_type=CredentialType.PASSWORD)
    credential_id = str(created.credential.credential_id).upper()

    matches = await service.get_all(ids=[credential_id, "not-a-uuid"])

    assert matches == [created.credential]
    assert await service.get_all(ids=["not-a-uuid"]) == []


async def test_get_all_invalid_uuid_filter_matches_nothing(
    service: CredentialsService,
):
    await service.create(secret=_SECRET, secret_type=CredentialType.PASSWORD)
    assert await service.get_all(agent_id="not-a-uuid") == []
    assert await service.get_all(artifact_id="not-a-uuid") == []


async def test_update_changes_fields_and_emits_event_once(
    service: CredentialsService, events_service: RecordingEventsService
):
    created = await service.create(
        secret=_SECRET, secret_type=CredentialType.PASSWORD, username="admin"
    )
    await flush_background_tasks()
    updated = await service.update(
        credential_id=created.credential.credential_id,
        status=CredentialStatus.VALID,
        description="cracked",
        tags=["win"],
    )
    await flush_background_tasks()
    assert updated.status == CredentialStatus.VALID
    assert updated.description == "cracked"
    assert len(events_service.events_of_type(EventType.CREDENTIAL_UPDATED)) == 1

    # A no-op update changes nothing and emits no further event.
    await service.update(
        credential_id=created.credential.credential_id,
        status=CredentialStatus.VALID,
        description="cracked",
        tags=["win"],
    )
    await flush_background_tasks()
    assert len(events_service.events_of_type(EventType.CREDENTIAL_UPDATED)) == 1


async def test_update_missing_raises(service: CredentialsService):
    with pytest.raises(CredentialNotFoundError):
        await service.update(credential_id=uuid.uuid4(), status=CredentialStatus.VALID)


async def test_delete_emits_event_with_pre_delete_snapshot(
    service: CredentialsService, events_service: RecordingEventsService
):
    created = await service.create(
        secret=_SECRET, secret_type=CredentialType.PASSWORD, username="admin"
    )
    await service.delete(credential_id=created.credential.credential_id)
    await flush_background_tasks()
    deleted_events = events_service.events_of_type(EventType.CREDENTIAL_DELETED)
    assert len(deleted_events) == 1
    assert deleted_events[0].data["username"] == "admin"
    assert _no_secret_leaked(events_service)
    with pytest.raises(CredentialNotFoundError):
        await service.get(credential_id=created.credential.credential_id)


async def test_delete_missing_raises(service: CredentialsService):
    with pytest.raises(CredentialNotFoundError):
        await service.delete(credential_id=uuid.uuid4())


async def test_database_error_is_converted(
    service: CredentialsService,
    credentials_database: CredentialsDatabase,
    monkeypatch: pytest.MonkeyPatch,
):
    async def _boom(*args, **kwargs):
        raise BaseDatabaseError(message="disk on fire")

    # Inject an infrastructure failure at the database to assert the service converts it
    # into its own error, chained, per docs/agents/layers-and-errors.md.
    monkeypatch.setattr(credentials_database, "upsert", _boom)
    with pytest.raises(CredentialsDatabaseError) as exc_info:
        await service.create(secret=_SECRET, secret_type=CredentialType.PASSWORD)
    assert isinstance(exc_info.value.__cause__, BaseDatabaseError)


async def test_create_rejects_unpaired_surrogate_in_metadata(
    service: CredentialsService,
):
    # An unpaired surrogate is a valid str but has no UTF-8 encoding; rejecting it at the
    # boundary stops it collapsing distinct identities and crashing JSON serialization.
    for kwargs in (
        {"realm": "corp\ud800"},
        {"username": "admin\ud800"},
        {"tags": ["bad\ud800tag"]},
        {"origin": "src\ud800"},
        {"host": "dc\ud800"},
    ):
        with pytest.raises(InvalidCredentialFieldError):
            await service.create(
                secret=_SECRET, secret_type=CredentialType.PASSWORD, **kwargs
            )
    assert await service.get_all() == []


@pytest.mark.parametrize(
    "credential_data",
    [
        {"bad": {1, 2}},
        {"nan": float("nan")},
        {"inf": float("inf")},
        {1: "non-string-key"},
    ],
)
async def test_create_rejects_non_json_credential_data(
    service: CredentialsService, credential_data: dict
):
    with pytest.raises(InvalidCredentialFieldError):
        await service.create(
            secret=_SECRET,
            secret_type=CredentialType.PASSWORD,
            credential_data=credential_data,
        )
    assert await service.get_all() == []


@pytest.mark.parametrize("tags", [123, {"a": "b"}])
async def test_create_rejects_non_sequence_tags(service: CredentialsService, tags):
    with pytest.raises(InvalidCredentialFieldError):
        await service.create(
            secret=_SECRET, secret_type=CredentialType.PASSWORD, tags=tags
        )


async def test_get_all_rejects_unencodable_string_filter(service: CredentialsService):
    with pytest.raises(InvalidCredentialFieldError):
        await service.get_all(realm="corp\ud800")


async def test_update_detects_json_type_change(service: CredentialsService):
    created = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        credential_data={"flag": 1},
    )
    # 1 and True are equal in Python; the update must still persist the type change.
    updated = await service.update(
        credential_id=created.credential.credential_id,
        credential_data={"flag": True},
    )
    assert updated.credential_data["flag"] is True
    reloaded = await service.get(credential_id=created.credential.credential_id)
    assert reloaded.credential_data["flag"] is True


async def test_get_all_rejects_nul_byte_in_filter(service: CredentialsService):
    with pytest.raises(InvalidCredentialFieldError):
        await service.get_all(realm="corp\x00")


def _nested(levels: int) -> dict[str, object]:
    # A mapping is one level, and each list in it one more.
    value: object = "leaf"
    for _ in range(levels - 1):
        value = [value]
    return {"nested": value}


@pytest.mark.parametrize("levels", [65, 100_000])
async def test_data_nested_too_deeply_is_refused(
    service: CredentialsService, levels: int
):
    existing = await service.create(secret=_SECRET, secret_type=CredentialType.PASSWORD)
    data = _nested(levels=levels)

    for store in (
        service.create(
            secret="other", secret_type=CredentialType.PASSWORD, credential_data=data
        ),
        service.create_many(
            items=[
                CredentialInput(
                    secret="other",
                    secret_type=CredentialType.PASSWORD,
                    credential_data=data,
                )
            ]
        ),
        service.update(
            credential_id=existing.credential.credential_id, credential_data=data
        ),
    ):
        with pytest.raises(InvalidCredentialFieldError, match="nested"):
            await store

    assert await service.get_all() == [existing.credential]


async def test_the_deepest_accepted_data_can_still_be_sent(
    service: CredentialsService, events_service: RecordingEventsService
):
    result = await service.create(
        secret=_SECRET,
        secret_type=CredentialType.PASSWORD,
        credential_data=_nested(levels=64),
    )
    await flush_background_tasks()

    # The event and the list response, each with what is around the data.
    (event,) = events_service.events_of_type(EventType.CREDENTIAL_CREATED)
    to_json({"type": "event", "data": event.data})
    models = [credential_to_model(credential=result.credential)]
    TypeAdapter(list[CredentialModel]).dump_json(models)
