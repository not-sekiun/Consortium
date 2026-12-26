import asyncio
import datetime
import io
import pathlib
import shutil
import threading
import uuid

import pytest

from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    ResourceIDReservationNotFoundError,
    ResourceNotFoundError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.repository_models import RepositoryName
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.objects.repository_objects import RepositoryResourceRecord
from consortium.server.server_services import ExtensionServices, build_server_services
from consortium.server.services.repository_service import RepositoryService

pytestmark = pytest.mark.anyio

# A resource name carrying non-ASCII characters. Used to pin Unicode round-tripping
# through the SQL metadata store.
_NON_ASCII_NAME = "wörker.txt"


def _resource_record(
    resource_id: uuid.UUID,
    name: str,
    is_directory: bool = False,
) -> RepositoryResourceRecord:
    return RepositoryResourceRecord(
        resource_id=resource_id,
        name=name,
        description="",
        datetime_created=datetime.datetime(2024, 1, 1, tzinfo=datetime.UTC),
        is_directory=is_directory,
        data={},
    )


@pytest.fixture
def repo_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "repo"
    d.mkdir()
    return d


@pytest.fixture
def service(
    repo_dir: pathlib.Path, repository_database: RepositoryDatabase
) -> RepositoryService:
    return RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )


# ---------------------------------------------------------------------------
# load_repository_metadata - empty store
# ---------------------------------------------------------------------------


async def test_load_repository_metadata_empty_database_leaves_resources_empty(
    service: RepositoryService, repo_dir: pathlib.Path
):
    await service.load_repository_metadata()
    assert service.get_all_resources() == []
    assert not (repo_dir / ".repository.json").exists()


# ---------------------------------------------------------------------------
# load_repository_metadata - loads valid files and directories from SQL
# ---------------------------------------------------------------------------


async def test_load_repository_metadata_loads_file_resource(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    f = await service.create_file(content="hello", name="hello.txt")
    resource_id = str(f.resource_id)

    svc2 = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await svc2.load_repository_metadata()
    resources = svc2.get_all_resources()
    assert len(resources) == 1
    assert str(resources[0].resource_id) == resource_id


async def test_load_repository_metadata_loads_directory_resource(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    d = await service.create_directory(name="mydir")
    resource_id = str(d.resource_id)

    svc2 = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await svc2.load_repository_metadata()
    resources = svc2.get_all_resources()
    assert len(resources) == 1
    assert str(resources[0].resource_id) == resource_id


# ---------------------------------------------------------------------------
# Creating, adding, finding and deleting resources, for files and directories alike
# ---------------------------------------------------------------------------


@pytest.fixture(params=["file", "directory"])
def kind(request):
    return request.param


async def _create(service, kind, **kwargs):
    if kind == "file":
        return await service.create_file(
            content=kwargs.pop("content", "data"), **kwargs
        )
    return await service.create_directory(**kwargs)


def _source(tmp_path, kind, name="source"):
    source = tmp_path / name
    if kind == "file":
        source.write_text("hello")
    else:
        source.mkdir()
        (source / "inner.txt").write_text("hello")
    return source


async def _add(service, kind, **kwargs):
    return await getattr(service, f"add_{kind}")(**kwargs)


async def test_created_resources_are_stored_under_their_id_and_recorded(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
    kind,
):
    resource = await _create(service, kind, name="archive.tar.gz")

    # The name is recorded whole, multi-part suffix included, and none of it reaches
    # the on-disk path.
    assert resource.name == "archive.tar.gz"
    assert resource.path == repo_dir / str(resource.resource_id)
    assert resource.path.is_dir() is (kind == "directory")
    assert service.get_all_resources() == [resource]
    assert (
        service.get_resource_by_resource_id(resource_id=str(resource.resource_id))
        is resource
    )
    assert not (repo_dir / ".repository.json").exists()
    persisted = await repository_database.get_all_resources(service.repository_name)
    assert [str(record.resource_id) for record in persisted] == [
        str(resource.resource_id)
    ]


async def test_binary_file_content_is_stored(service: RepositoryService):
    created = await service.create_file(content=b"\x00\x01\x02")
    assert created.path.read_bytes() == b"\x00\x01\x02"


@pytest.mark.parametrize("copy", [False, True])
@pytest.mark.parametrize("as_string", [False, True], ids=["path", "string"])
async def test_added_resources_move_or_copy_the_source_and_keep_its_name(
    service: RepositoryService, tmp_path: pathlib.Path, kind, copy, as_string
):
    source = _source(tmp_path, kind, name="original.dat")

    resource = await _add(
        service, kind, path=str(source) if as_string else source, copy=copy
    )

    assert source.exists() is copy
    assert resource.path.exists()
    assert resource.name == "original.dat"
    assert resource.path.name == str(resource.resource_id)


@pytest.mark.parametrize("operation", ["create", "add"])
async def test_a_resource_id_must_be_reserved_before_use(
    service: RepositoryService, tmp_path: pathlib.Path, kind, operation
):
    async def _make(resource_id):
        if operation == "create":
            return await _create(service, kind, resource_id=resource_id)
        return await _add(
            service,
            kind,
            path=_source(tmp_path, kind, str(resource_id)),
            resource_id=resource_id,
        )

    reserved = service.reserve_resource_id()
    assert isinstance(reserved, uuid.UUID)
    assert str((await _make(reserved)).resource_id) == str(reserved)
    with pytest.raises(ResourceIDReservationNotFoundError):
        await _make(uuid.uuid4())


# Content that is still arriving until `release` is set.
class _SlowContent(io.RawIOBase):
    def __init__(self) -> None:
        self.reading = threading.Event()
        self.release = threading.Event()

    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        self.reading.set()
        self.release.wait(timeout=10)
        return b""


async def test_a_large_file_does_not_hold_up_changes_to_other_resources(
    service: RepositoryService,
):
    other = await service.create_file(content=b"other")
    reserved = service.reserve_resource_id()
    content = _SlowContent()
    creation = asyncio.create_task(
        service.create_file(content=content, resource_id=reserved)
    )
    try:
        assert await asyncio.to_thread(content.reading.wait, 5)

        async with asyncio.timeout(5):
            await service.update_resource_by_resource_id(
                resource_id=other.resource_id, name="renamed"
            )
            await service.delete_resource_by_resource_id(resource_id=other.resource_id)
            created = await service.create_file(content=b"third")
            # Its ID is taken, and it is not listed until it is complete.
            with pytest.raises(ResourceIDReservationNotFoundError):
                await service.create_file(content=b"again", resource_id=reserved)
        assert service.get_all_resources() == [created]
    finally:
        content.release.set()

    slow = await creation
    assert service.get_all_resources() == [created, slow]


class _FailingContent(io.RawIOBase):
    def readable(self) -> bool:
        return True

    def read(self, size: int = -1) -> bytes:
        raise OSError("The upload broke off.")


# The cleanup of a failed create must not remove what the next one puts under the same ID.
# Whether the two overlap depends on timing, so it is tried many times.
async def test_a_reserved_id_can_be_used_again_as_soon_as_a_create_fails(
    service: RepositoryService,
):
    async def _retry(resource_id: uuid.UUID):
        while True:
            try:
                return await service.create_file(
                    content=b"kept", resource_id=resource_id
                )
            except ResourceIDReservationNotFoundError:
                await asyncio.sleep(0)

    for _ in range(200):
        reserved = service.reserve_resource_id()
        failing = asyncio.create_task(
            service.create_file(content=_FailingContent(), resource_id=reserved)
        )
        # It takes the ID before the retry can.
        await asyncio.sleep(0)
        async with asyncio.timeout(5):
            retried = await _retry(resource_id=reserved)
        with pytest.raises(RepositoryResourceFileSystemError):
            await failing

        assert retried.path.read_bytes() == b"kept"


async def test_adding_a_missing_source_is_a_resource_error(
    service: RepositoryService, tmp_path: pathlib.Path, kind
):
    # Placement failures keep the object layer's resource error.
    with pytest.raises(RepositoryResourceFileSystemError):
        await _add(service, kind, path=tmp_path / "does_not_exist")


@pytest.mark.parametrize("already_gone", [False, True])
async def test_deleted_resources_are_gone(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    kind,
    already_gone,
):
    # A resource already removed from disk still deletes: refusing would leave its record
    # permanently undeletable.
    resource = await _create(service, kind)
    if already_gone:
        if kind == "file":
            resource.path.unlink()
        else:
            shutil.rmtree(resource.path)

    await service.delete_resource_by_resource_id(resource_id=str(resource.resource_id))

    assert service.get_all_resources() == []
    assert not resource.path.exists()
    assert await repository_database.get_all_resources(service.repository_name) == []
    with pytest.raises(ResourceNotFoundError):
        service.get_resource_by_resource_id(resource_id=str(resource.resource_id))
    with pytest.raises(ResourceNotFoundError):
        await service.delete_resource_by_resource_id(
            resource_id=str(resource.resource_id)
        )


# ---------------------------------------------------------------------------
# update_resource_by_resource_id
# ---------------------------------------------------------------------------


async def test_update_resource_name_is_recorded_verbatim_and_renames_nothing_on_disk(
    service: RepositoryService,
):
    f = await service.create_file(content="data", name="report.txt")
    stored_path = f.path

    updated = await service.update_resource_by_resource_id(
        resource_id=f.resource_id, name="notes.md"
    )

    # A rename is metadata only. The name is taken exactly as given, including an
    # extension that says nothing about the file's actual content, and the file itself
    # stays where it is.
    assert updated.name == "notes.md"
    assert updated.path == stored_path
    assert stored_path.exists()


# ---------------------------------------------------------------------------
# persisted metadata shape & encoding
# ---------------------------------------------------------------------------


async def test_saved_metadata_records_the_whole_name(
    service: RepositoryService, repository_database: RepositoryDatabase
):
    f = await service.create_file(content="data", name="report.tar.gz")

    record = await repository_database.get_resource_by_resource_id(
        repository=service.repository_name,
        resource_id=f.resource_id,
    )

    assert record is not None
    assert record.name == "report.tar.gz"


async def test_saved_metadata_reloads_after_a_round_trip(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    f = await service.create_file(content="data", name="report.tar.gz")

    reloaded = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await reloaded.load_repository_metadata()

    resource = reloaded.get_resource_by_resource_id(resource_id=f.resource_id)
    assert resource.name == "report.tar.gz"
    assert resource.path.name == str(f.resource_id)


async def test_load_repository_metadata_falls_back_to_the_resource_id_for_an_unnamed_entry(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    # An entry recording an empty name still has to load as something servable, so the
    # resource ID the object already fell back to is kept rather than overwritten.
    resource_id = uuid.uuid4()
    (repo_dir / str(resource_id)).write_text("content")
    await repository_database.create_resource(
        repository=service.repository_name,
        record=_resource_record(resource_id, name=""),
    )

    await service.load_repository_metadata()

    assert service.get_all_resources()[0].name == str(resource_id)


async def test_metadata_round_trips_non_ascii_names(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    await service.create_file(content="hello", name=_NON_ASCII_NAME)

    reloaded = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await reloaded.load_repository_metadata()

    assert reloaded.get_all_resources()[0].name == _NON_ASCII_NAME


async def test_load_repository_metadata_database_error_is_a_service_error(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    monkeypatch: pytest.MonkeyPatch,
):
    database_error = BaseDatabaseError("database unavailable")

    async def fail_read(*args, **kwargs):
        raise database_error

    monkeypatch.setattr(repository_database, "get_all_resources", fail_read)

    with pytest.raises(RepositoryDatabaseError, match="database unavailable") as raised:
        await service.load_repository_metadata()
    assert raised.value.__cause__ is database_error


# ---------------------------------------------------------------------------
# load_repository_metadata - missing files, and ServerServices exposure
# ---------------------------------------------------------------------------


async def test_load_repository_metadata_retains_missing_records(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    present = await service.create_file(content="ok", name="present.txt")
    missing = await service.create_file(content="gone", name="missing.txt")
    missing.path.unlink()
    before = await repository_database.get_all_resources(service.repository_name)

    inspector = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await inspector.load_repository_metadata()

    resources_by_id = {str(r.resource_id): r for r in inspector.get_all_resources()}
    assert set(resources_by_id) == {str(present.resource_id), str(missing.resource_id)}
    assert resources_by_id[str(present.resource_id)].exists_on_disk is True
    assert resources_by_id[str(missing.resource_id)].exists_on_disk is False
    assert resources_by_id[str(missing.resource_id)].size is None
    assert resources_by_id[str(missing.resource_id)].datetime_modified is None
    assert (
        await repository_database.get_all_resources(service.repository_name) == before
    )


async def test_delete_preserves_unrelated_missing_record(
    service: RepositoryService,
    repo_dir: pathlib.Path,
    repository_database: RepositoryDatabase,
):
    target = await service.create_file(content="delete-me", name="target.txt")
    unrelated_missing = await service.create_file(
        content="keep-record", name="missing.txt"
    )
    unrelated_missing.path.unlink()

    inspector = RepositoryService(
        repository_directory_path=repo_dir,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )
    await inspector.load_repository_metadata()
    await inspector.delete_resource_by_resource_id(resource_id=target.resource_id)

    persisted = await repository_database.get_all_resources(service.repository_name)
    assert [str(record.resource_id) for record in persisted] == [
        str(unrelated_missing.resource_id)
    ]


def test_build_server_services_exposes_repository_services(tmp_path: pathlib.Path):
    services = build_server_services(
        server_config=ServerConfigModel(),
        logging_config=LoggingConfigModel(level="CRITICAL"),
        log_color=False,
        server_data_directory=tmp_path,
    )

    for kind in ("payloads", "assets", "artifacts"):
        repository_service = getattr(services, f"{kind}_repository_service")
        assert isinstance(repository_service, RepositoryService)
        assert repository_service.repository_name == kind
        assert (
            getattr(services, f"{kind}_service")._repository_service
            is repository_service
        )
        assert (
            f"{kind}_repository_service" not in ExtensionServices.__dataclass_fields__
        )
