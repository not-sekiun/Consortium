import pathlib
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.framework.event_hooks import EventType
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.objects.user_account_objects import UserAccount
from consortium.framework.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    ResourceNotFoundError,
)
from consortium.framework.service_exceptions.user_accounts_service_exceptions import (
    UserAccountIDNotFoundError,
)
from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.services.assets_service import AssetsService
from consortium.server.services.repository_service import RepositoryService
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


@pytest.fixture
def repo_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "assets_repo"
    d.mkdir()
    return d


@pytest.fixture
def repo_service(
    repo_dir: pathlib.Path, repository_database: RepositoryDatabase
) -> RepositoryService:
    return RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def user_accounts_service() -> MagicMock:
    service = MagicMock(spec=["get", "get_all"])
    service.get = AsyncMock()
    service.get_all = AsyncMock()
    return service


@pytest.fixture
def service(
    events_service: RecordingEventsService,
    repo_service: RepositoryService,
    user_accounts_service: MagicMock,
) -> AssetsService:
    return AssetsService(
        events_service=events_service,
        repository_service=repo_service,
        user_accounts_service=user_accounts_service,
    )


async def test_asset_lifecycle_emits_created_updated_and_deleted_events(
    service: AssetsService,
    events_service: RecordingEventsService,
):
    reserved_id = service.reserve_id()
    asset = await service.create_file(
        content="hello", name="hello.txt", resource_id=reserved_id
    )
    await flush_background_tasks()
    assert str(asset.resource_id) == str(reserved_id)
    assert len(events_service.events_of_type(EventType.ASSET_CREATED)) == 1
    assert service.get(resource_id=str(reserved_id)).name == "hello.txt"

    updated = await service.update(resource_id=str(reserved_id), name="renamed.txt")
    await flush_background_tasks()
    assert updated.name == "renamed.txt"
    assert len(events_service.events_of_type(EventType.ASSET_UPDATED)) == 1

    await service.delete(resource_id=str(reserved_id))
    await flush_background_tasks()
    assert service.get_all() == []
    assert len(events_service.events_of_type(EventType.ASSET_DELETED)) == 1

    with pytest.raises(ResourceNotFoundError):
        service.get(resource_id=str(reserved_id))


async def test_failed_asset_create_or_update_rolls_back_without_emitting_event(
    service: AssetsService,
    repository_database: RepositoryDatabase,
    events_service: RecordingEventsService,
    monkeypatch: pytest.MonkeyPatch,
):
    asset = await service.create_file(content="x", name="original.txt")
    await flush_background_tasks()
    events_service.clear()

    fail_db = AsyncMock(side_effect=BaseDatabaseError(message="injected db failure"))
    monkeypatch.setattr(repository_database, "create", fail_db)
    monkeypatch.setattr(repository_database, "update", fail_db)

    with pytest.raises(RepositoryDatabaseError):
        await service.create_file(content="new", name="failed.txt")
    with pytest.raises(RepositoryDatabaseError):
        await service.update(asset.resource_id, name="failed.txt")
    await flush_background_tasks()

    assert len(service.get_all()) == 1
    assert service.get(asset.resource_id).name == "original.txt"
    assert events_service.events == []


async def test_create_file_records_user_account_attribution(
    service: AssetsService,
    user_accounts_service: MagicMock,
):
    anon = await service.create_file(content="anon", name="anon.txt")
    assert anon.data == {"user_account": None}
    user_accounts_service.get.assert_not_called()

    user_account_id = uuid.uuid4()
    user_accounts_service.get.return_value = MagicMock(
        user_account_id=user_account_id,
        username="uploader",
        role=RoleReference(role_id=uuid.uuid4(), name="ADMIN", description=""),
    )
    owned = await service.create_file(
        content="owned",
        name="owned.txt",
        user_account_id=user_account_id,
    )
    assert owned.data == {
        "user_account": {
            "user_account_id": str(user_account_id),
            "username": "uploader",
            "role": "ADMIN",
        }
    }
    user_accounts_service.get.assert_awaited_once_with(
        user_account_id=user_account_id,
    )


@pytest.mark.parametrize("account_exists", [False, True])
async def test_asset_serialization_resolves_live_account_and_omits_password(
    service: AssetsService,
    user_accounts_service: MagicMock,
    account_exists: bool,
):
    account = UserAccount(
        user_account_id=uuid.uuid4(),
        username="uploader",
        password_hash="private-password",
        role=RoleReference(role_id=uuid.uuid4(), name="ADMIN", description=""),
    )
    user_accounts_service.get.return_value = account

    asset = await service.create_file(
        content="asset",
        name="asset.txt",
        user_account_id=account.user_account_id,
    )
    stored_data = dict(asset.data)
    if not account_exists:
        user_accounts_service.get.side_effect = UserAccountIDNotFoundError(
            user_account_id=str(account.user_account_id)
        )
    serialized = await asset.to_json()
    expected = (
        {
            "user_account_id": str(account.user_account_id),
            "username": account.username,
            "role": account.role.to_json(),
        }
        if account_exists
        else None
    )
    assert serialized["data"]["resolved_user_account"] == expected
    assert asset.data == stored_data
    assert "private-password" not in str(serialized)


async def test_asset_without_account_serializes_without_lookup(
    service: AssetsService, user_accounts_service: MagicMock
):
    asset = await service.create_file(content="asset", name="asset.txt")
    assert await asset.resolve_user_account() is None
    assert (await asset.to_json())["data"]["resolved_user_account"] is None
    user_accounts_service.get.assert_not_awaited()


async def test_serialized_assets_match_their_own_json_with_one_account_lookup(
    service: AssetsService, user_accounts_service: MagicMock
):
    live, deleted = (
        UserAccount(
            user_account_id=uuid.uuid4(),
            username=username,
            password_hash="private-password",
            role=RoleReference(role_id=uuid.uuid4(), name="ADMIN", description=""),
        )
        for username in ("live", "deleted")
    )
    user_accounts_service.get.side_effect = [live, deleted]
    assets = [
        await service.create_file(content="", user_account_id=user_account_id)
        for user_account_id in (live.user_account_id, deleted.user_account_id, None)
    ]
    user_accounts_service.get.reset_mock()
    user_accounts_service.get_all.return_value = [live]

    serialized = await service.serialize_assets(assets=assets)

    user_accounts_service.get_all.assert_awaited_once_with(
        ids={str(live.user_account_id), str(deleted.user_account_id)}
    )
    user_accounts_service.get.assert_not_awaited()
    user_accounts_service.get.side_effect = [
        live,
        UserAccountIDNotFoundError(user_account_id=str(deleted.user_account_id)),
    ]
    assert serialized == [await asset.to_json() for asset in assets]


async def test_serialize_assets_asks_for_no_account_when_no_assets_have_one(
    service: AssetsService, user_accounts_service: MagicMock
):
    asset = await service.create_file(content="asset", name="asset.txt")
    user_accounts_service.get_all.return_value = []

    serialized = await service.serialize_assets(assets=[asset])

    # An empty collection of IDs costs the accounts service no query.
    user_accounts_service.get_all.assert_awaited_once_with(ids=set())
    assert serialized == [await asset.to_json()]


async def test_add_asset_missing_source_raises_resource_error(
    service: AssetsService, tmp_path: pathlib.Path
):
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_file(path=tmp_path / "absent.txt")
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.add_directory(path=tmp_path / "absent_dir")


async def test_asset_list_filters_searches_and_sorts_by_its_fields(
    service: AssetsService, user_accounts_service: MagicMock
):
    account = UserAccount(
        user_account_id=uuid.uuid4(),
        username="uploader",
        password_hash="pw",
        role=RoleReference(role_id=uuid.uuid4(), name="ADMIN", description=""),
    )
    user_accounts_service.get.return_value = account
    first = await service.create_file(
        content="1",
        name="zulu",
        description="first upload",
        user_account_id=account.user_account_id,
    )
    second = await service.create_file(
        content="2", name="alpha", description="second upload"
    )

    both = [first.resource_id, second.resource_id]

    def listed(**filters):
        return [item.resource_id for item in service.get_all(**filters)]

    for filters, expected in (
        ({}, both),
        ({"user_account_id": str(account.user_account_id).upper()}, both[:1]),
        # Not even the asset without an uploader.
        ({"user_account_id": "not-a-uuid"}, []),
        ({"search": "ZUL"}, both[:1]),
        ({"search": "second"}, both[1:]),
        ({"sort": "-datetime_created"}, both[::-1]),
        ({"sort": "name"}, both[::-1]),
        ({"ids": both[1:]}, both[1:]),
        ({"id_prefix": str(both[0])}, both[:1]),
        ({"limit": 1, "offset": 1}, both[1:]),
    ):
        assert listed(**filters) == expected, filters
    user_accounts_service.get_all.assert_not_called()
