import asyncio
import io
import os
import pathlib
import shutil
import threading
from functools import partial

import pytest
from pydantic import BaseModel

from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryObjectError,
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    RepositoryResourceDataSchemaError,
    ResourceAlreadyExistsError,
    ResourceIDReservationNotFoundError,
    ResourceNotFoundError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.services.repository_service import RepositoryService

pytestmark = pytest.mark.anyio


@pytest.fixture
def service(tmp_path: pathlib.Path, repository_database: RepositoryDatabase):
    directory = tmp_path / "repo"
    directory.mkdir()
    return RepositoryService(
        repository_directory_path=directory,
        repository_database=repository_database,
        repository_name=RepositoryName.ASSETS,
    )


async def _fail_db(*args, **kwargs):
    raise BaseDatabaseError("injected database failure")


async def _read_metadata(repository_database: RepositoryDatabase):
    records = await repository_database.get_all_resources(RepositoryName.ASSETS)
    return {str(record.resource_id): record for record in records}


async def _concurrently(*operations):
    async def run(operation):
        try:
            return await operation()
        except Exception as exc:
            return exc

    return list(await asyncio.gather(*(run(operation) for operation in operations)))


async def test_concurrent_creates_preserve_every_record(
    service: RepositoryService, repository_database: RepositoryDatabase
):
    first, second = await _concurrently(
        partial(service.create_file, content="first"),
        partial(service.create_directory, name="second"),
    )
    assert isinstance(first, RepositoryFile)
    assert isinstance(second, RepositoryDirectory)
    assert set(await _read_metadata(repository_database)) == {
        str(first.resource_id),
        str(second.resource_id),
    }


async def test_concurrent_create_and_delete_keep_index_consistent(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
):
    old = await service.create_file(content="old")
    created, deleted = await _concurrently(
        partial(service.create_file, content="new"),
        partial(service.delete_resource_by_resource_id, old.resource_id),
    )
    assert isinstance(created, RepositoryFile)
    assert deleted is None
    assert not old.path.exists()
    assert set(await _read_metadata(repository_database)) == {str(created.resource_id)}
    assert service.get_all_resources() == [created]


async def test_concurrent_deletes_return_one_success_and_one_not_found(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
):
    resource = await service.create_file(content="old")
    delete = partial(service.delete_resource_by_resource_id, resource.resource_id)
    results = await _concurrently(delete, delete)
    assert results.count(None) == 1
    assert sum(isinstance(result, ResourceNotFoundError) for result in results) == 1
    assert await _read_metadata(repository_database) == {}


async def test_concurrent_update_and_delete_do_not_reintroduce_resource(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
):
    resource = await service.create_file(content="old")
    updated, deleted = await _concurrently(
        partial(
            service.update_resource_by_resource_id, resource.resource_id, name="new"
        ),
        partial(service.delete_resource_by_resource_id, resource.resource_id),
    )
    assert updated is resource or isinstance(updated, ResourceNotFoundError)
    assert deleted is None
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}


async def test_reservation_can_be_consumed_only_once(service: RepositoryService):
    reserved = service.reserve_resource_id()
    create = partial(service.create_file, content="x", resource_id=reserved)
    results = await _concurrently(create, create)
    assert sum(isinstance(result, RepositoryFile) for result in results) == 1
    assert (
        sum(
            isinstance(result, ResourceIDReservationNotFoundError) for result in results
        )
        == 1
    )
    with pytest.raises(ResourceIDReservationNotFoundError):
        await service.create_file(content="x", resource_id=reserved)


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("reserved", [False, True])
async def test_failed_create_restores_memory_and_reservation(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    monkeypatch,
    directory,
    reserved,
):
    survivor = await service.create_file(content="survivor")
    resource_id = service.reserve_resource_id() if reserved else None
    create = service.create_directory if directory else service.create_file
    kwargs = {} if directory else {"content": "new"}
    with monkeypatch.context() as patch:
        patch.setattr(repository_database, "create_resource", _fail_db)
        with pytest.raises(RepositoryDatabaseError):
            await create(resource_id=resource_id, **kwargs)

    assert service.get_all_resources() == [survivor]
    assert set(await _read_metadata(repository_database)) == {str(survivor.resource_id)}
    assert set(service.repository_directory_path.iterdir()) == {survivor.path}
    # The reservation is still held, so the failed create can be retried with it.
    if reserved:
        created = await create(resource_id=resource_id, **kwargs)
        assert str(created.resource_id) == str(resource_id)


@pytest.mark.parametrize("directory", [False, True])
async def test_failed_placement_restores_reservation(
    service: RepositoryService, tmp_path, directory
):
    reserved = service.reserve_resource_id()
    add = service.add_directory if directory else service.add_file
    with pytest.raises(RepositoryResourceFileSystemError):
        await add(path=tmp_path / "missing", resource_id=reserved)
    assert service.get_all_resources() == []
    # The reservation is still held.
    assert (
        await service.create_file(content="x", resource_id=reserved)
    ).resource_id == reserved


async def test_failed_cleanup_keeps_orphan_out_of_index_and_survivors_loadable(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    survivor = await service.create_file(content="survivor")
    reserved = service.reserve_resource_id()

    def fail_cleanup(resource):
        raise OSError("injected cleanup failure")

    with monkeypatch.context() as patch:
        patch.setattr(repository_database, "create_resource", _fail_db)
        patch.setattr(RepositoryFile, "delete", fail_cleanup)
        with pytest.raises(RepositoryDatabaseError):
            await service.create_file(content="orphan", resource_id=reserved)

    orphan = service.repository_directory_path / str(reserved)
    assert orphan.read_text() == "orphan"
    assert service.get_all_resources() == [survivor]
    reloaded = RepositoryService(
        repository_directory_path=service.repository_directory_path,
        repository_database=repository_database,
        repository_name=service.repository_name,
    )
    await reloaded.load_repository_metadata()
    assert len(reloaded.get_all_resources()) == 1
    assert reloaded.get_resource_by_resource_id(survivor.resource_id).path.exists()
    assert orphan.exists()


class _BrokenStream(io.BytesIO):
    # Stands for an upload that ends in an error after part of it was written.
    def read(self, size=-1):
        if chunk := super().read(size):
            return chunk
        raise OSError("injected read failure")


async def test_a_create_that_fails_part_way_leaves_nothing_behind(
    service: RepositoryService, tmp_path
):
    creates = [
        partial(service.create_file, content=_BrokenStream(b"part")),
        partial(
            service.create_directory,
            content=b"not an archive",
            archive_file_format="zip",
        ),
        partial(service.add_directory, path=tmp_path / "missing", copy=True),
    ]
    for create in creates:
        with pytest.raises(RepositoryObjectError):
            await create()

    assert list(service.repository_directory_path.iterdir()) == []
    assert service.get_all_resources() == []


# Moving a file copies it when it cannot be renamed, and then removes the original.
@pytest.mark.skipif(os.name != "nt", reason="other systems can move open files")
async def test_a_file_in_use_that_cannot_be_moved_is_not_left_in_both_places(
    service: RepositoryService, tmp_path
):
    source = _source(tmp_path, directory=False)

    with source.open(), pytest.raises(RepositoryResourceFileSystemError):
        await service.add_file(path=source)

    assert source.read_bytes() == b"original"
    assert list(service.repository_directory_path.iterdir()) == []


def _source(tmp_path, directory):
    source = tmp_path / "source"
    if directory:
        source.mkdir()
        (source / "content").write_bytes(b"original")
    else:
        source.write_bytes(b"original")
    return source


def _contents(path, directory):
    return (path / "content" if directory else path).read_bytes()


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("copy", [False, True])
async def test_failed_ingest_restores_source_and_reservation(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    tmp_path,
    monkeypatch,
    directory,
    copy,
):
    source = _source(tmp_path, directory)
    reserved = service.reserve_resource_id()
    add = service.add_directory if directory else service.add_file
    with monkeypatch.context() as patch:
        patch.setattr(repository_database, "create_resource", _fail_db)
        with pytest.raises(RepositoryDatabaseError):
            await add(path=source, resource_id=reserved, copy=copy)

    assert _contents(source, directory) == b"original"
    assert not (service.repository_directory_path / str(reserved)).exists()
    assert service.get_all_resources() == []
    await service.load_repository_metadata()
    assert service.get_all_resources() == []
    # The reservation is still held.
    assert (
        await service.create_file(content="x", resource_id=reserved)
    ).resource_id == reserved


@pytest.mark.parametrize("directory", [False, True])
@pytest.mark.parametrize("failure", ["move_back", "occupied_source"])
async def test_failed_move_back_preserves_bytes_and_logs_both_paths(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    tmp_path,
    monkeypatch,
    directory,
    failure,
):
    source = _source(tmp_path, directory)
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    move = shutil.move

    def fail_move_back(src, dst, *args, **kwargs):
        if pathlib.Path(src) == destination:
            raise OSError("injected move-back failure")
        return move(src, dst, *args, **kwargs)

    async def fail_save(*args, **kwargs):
        if failure == "occupied_source":
            source.write_bytes(b"replacement")
        await _fail_db()

    with monkeypatch.context() as patch:
        patch.setattr(repository_database, "create_resource", fail_save)
        if failure == "move_back":
            patch.setattr(shutil, "move", fail_move_back)
        add = service.add_directory if directory else service.add_file
        with pytest.raises(RepositoryDatabaseError):
            await add(path=source, resource_id=reserved)

    assert _contents(destination, directory) == b"original"
    assert service.get_all_resources() == []
    if failure == "occupied_source":
        assert source.read_bytes() == b"replacement"
    else:
        assert not source.exists()
    with pytest.raises(ResourceAlreadyExistsError):
        await service.create_file(content="overwrite", resource_id=reserved)
    assert _contents(destination, directory) == b"original"


@pytest.mark.parametrize("directory", [False, True])
async def test_move_back_also_handles_failure_after_placement_before_return(
    service: RepositoryService, tmp_path, monkeypatch, directory
):
    source = _source(tmp_path, directory)
    resource_type = RepositoryDirectory if directory else RepositoryFile
    place = resource_type.from_existing_path

    def place_then_fail(**kwargs):
        place(**kwargs)
        raise RuntimeError("injected post-placement failure")

    monkeypatch.setattr(resource_type, "from_existing_path", place_then_fail)
    add = service.add_directory if directory else service.add_file
    with pytest.raises(RuntimeError, match="post-placement"):
        await add(path=source)
    assert _contents(source, directory) == b"original"
    assert service.get_all_resources() == []
    assert list(service.repository_directory_path.iterdir()) == []


@pytest.mark.parametrize("failure", ["write", "serialization"])
async def test_failed_update_restores_live_fields_and_persisted_record(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    monkeypatch,
    failure,
):
    old_data = {"nested": {"value": "old"}}
    resource = await service.create_file(
        content="x", name="old", description="old description", data=old_data
    )
    with monkeypatch.context() as patch:
        if failure == "write":
            patch.setattr(
                repository_database, "update_resource_by_resource_id", _fail_db
            )
        new_data = (
            {"value": object()} if failure == "serialization" else {"value": "new"}
        )
        expected = TypeError if failure == "serialization" else RepositoryDatabaseError
        with pytest.raises(expected):
            await service.update_resource_by_resource_id(
                resource.resource_id, name="new", description="new", data=new_data
            )

    assert service.get_resource_by_resource_id(resource.resource_id) is resource
    assert (resource.name, resource.description) == ("old", "old description")
    assert resource.data == old_data
    persisted = (await _read_metadata(repository_database))[str(resource.resource_id)]
    assert persisted.data == old_data
    assert persisted.name == "old"


async def test_resource_whose_row_delete_failed_can_be_deleted_after_a_reload(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    missing = await service.create_directory()
    survivor = await service.create_file(content="survivor")
    with monkeypatch.context() as patch:
        patch.setattr(repository_database, "delete_resource_by_resource_id", _fail_db)
        with pytest.raises(RepositoryDatabaseError):
            await service.delete_resource_by_resource_id(missing.resource_id)
    assert service.get_all_resources() == [survivor]
    assert str(missing.resource_id) in await _read_metadata(repository_database)
    reloaded = RepositoryService(
        repository_directory_path=service.repository_directory_path,
        repository_database=repository_database,
        repository_name=service.repository_name,
    )
    await reloaded.load_repository_metadata()
    stale = reloaded.get_resource_by_resource_id(missing.resource_id)
    assert not stale.exists_on_disk
    await reloaded.delete_resource_by_resource_id(missing.resource_id)
    assert set(await _read_metadata(repository_database)) == {str(survivor.resource_id)}
    restored = reloaded.get_resource_by_resource_id(survivor.resource_id)
    assert restored.path.read_text() == "survivor"


async def test_repeated_load_replaces_previous_index(
    service: RepositoryService, repository_database: RepositoryDatabase
):
    old = await service.create_file(content="old")
    await repository_database.delete_resource_by_resource_id(
        repository=service.repository_name, resource_id=old.resource_id
    )
    await service.load_repository_metadata()
    assert service.get_all_resources() == []
    assert old.path.exists()
    assert await _read_metadata(repository_database) == {}


async def test_failed_load_preserves_previous_live_index(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    resource = await service.create_file(content="old")
    monkeypatch.setattr(repository_database, "get_all_resources", _fail_db)
    with pytest.raises(RepositoryDatabaseError):
        await service.load_repository_metadata()
    assert service.get_all_resources() == [resource]


async def test_missing_record_with_invalid_data_still_fails_validation(
    service: RepositoryService, repository_database: RepositoryDatabase
):
    class DataModel(BaseModel):
        required_value: int

    resource = await service.create_file(content="old")
    resource.path.unlink()
    before = await _read_metadata(repository_database)
    typed = RepositoryService(
        repository_directory_path=service.repository_directory_path,
        repository_database=repository_database,
        repository_name=service.repository_name,
        data_model=DataModel,
    )
    with pytest.raises(RepositoryResourceDataSchemaError):
        await typed.load_repository_metadata()
    assert await _read_metadata(repository_database) == before


async def test_unreadable_resource_is_not_loaded_as_missing(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    resource = await service.create_file(content="old")
    stat = pathlib.Path.stat
    before = await _read_metadata(repository_database)

    def deny_resource_stat(path, *args, **kwargs):
        if path == resource.path:
            raise PermissionError("injected stat failure")
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, "stat", deny_resource_stat)
    with pytest.raises(RepositoryResourceFileSystemError):
        await service.load_repository_metadata()
    assert service.get_all_resources() == [resource]
    assert await _read_metadata(repository_database) == before


@pytest.mark.parametrize("directory", [False, True])
async def test_occupied_destination_add_does_not_move_retained_bytes(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    directory: bool,
):
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    if directory:
        destination.mkdir()
        (destination / "content").write_bytes(b"retained")
    else:
        destination.write_bytes(b"retained")

    missing_source = tmp_path / "missing_source"
    add = service.add_directory if directory else service.add_file
    with pytest.raises(ResourceAlreadyExistsError):
        await add(path=missing_source, resource_id=reserved, copy=False)

    assert _contents(destination, directory) == b"retained"
    assert not missing_source.exists()
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}
    # The reservation is still held: a retry gets as far as the occupied destination.
    with pytest.raises(ResourceAlreadyExistsError):
        await add(path=missing_source, resource_id=reserved, copy=False)


@pytest.mark.parametrize("directory", [False, True])
async def test_cancelled_move_during_placement_restores_source_and_reservation(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    monkeypatch,
    directory: bool,
):
    source = _source(tmp_path, directory)
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    resource_type = RepositoryDirectory if directory else RepositoryFile
    original_from_existing = resource_type.from_existing_path

    entered = threading.Event()
    release = threading.Event()

    def slow_from_existing(*args, **kwargs):
        entered.set()
        release.wait(timeout=5)
        return original_from_existing(*args, **kwargs)

    monkeypatch.setattr(resource_type, "from_existing_path", slow_from_existing)
    add = service.add_directory if directory else service.add_file
    task = asyncio.create_task(add(path=source, resource_id=reserved, copy=False))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert _contents(source, directory) == b"original"
    assert not destination.exists()
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}
    assert (
        await service.create_file(content="retry", resource_id=reserved)
    ).resource_id == reserved


async def test_cancelled_create_during_placement_cleans_up_disk_and_reservation(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    original_create = RepositoryFile.create

    entered = threading.Event()
    release = threading.Event()

    def slow_create(*args, **kwargs):
        entered.set()
        release.wait(timeout=5)
        return original_create(*args, **kwargs)

    monkeypatch.setattr(RepositoryFile, "create", slow_create)
    task = asyncio.create_task(service.create_file(content="new", resource_id=reserved))
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert not destination.exists()
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}
    assert (
        await service.create_file(content="retry", resource_id=reserved)
    ).resource_id == reserved


async def test_cancelled_move_during_sql_persistence_undoes_db_and_disk(
    service: RepositoryService,
    repository_database: RepositoryDatabase,
    tmp_path: pathlib.Path,
    monkeypatch,
):
    source = _source(tmp_path, directory=False)
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    original_create_resource = repository_database.create_resource

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_create_resource(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_create_resource(*args, **kwargs)

    monkeypatch.setattr(repository_database, "create_resource", slow_create_resource)
    task = asyncio.create_task(
        service.add_file(path=source, resource_id=reserved, copy=False)
    )
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert source.read_bytes() == b"original"
    assert not destination.exists()
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}
    # The reservation is still held, so the move can be retried with it.
    moved = await service.add_file(path=source, resource_id=reserved, copy=False)
    assert moved.resource_id == reserved


async def test_cancelled_create_retains_consistent_resource_when_sql_undo_fails(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    reserved = service.reserve_resource_id()
    destination = service.repository_directory_path / str(reserved)
    original_create_resource = repository_database.create_resource

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_create_resource(*args, **kwargs):
        entered.set()
        await release.wait()
        return await original_create_resource(*args, **kwargs)

    monkeypatch.setattr(repository_database, "create_resource", slow_create_resource)
    monkeypatch.setattr(repository_database, "delete_resource_by_resource_id", _fail_db)
    task = asyncio.create_task(
        service.create_file(content="persisted", resource_id=reserved)
    )
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert destination.read_text() == "persisted"
    assert str(reserved) in await _read_metadata(repository_database)
    assert service.get_resource_by_resource_id(reserved).path == destination
    # The reservation was consumed by the retained resource.
    with pytest.raises(ResourceIDReservationNotFoundError):
        await service.create_file(content="again", resource_id=reserved)


async def test_cancelled_delete_during_disk_removal_still_deregisters_memory_and_sql(
    service: RepositoryService, repository_database: RepositoryDatabase, monkeypatch
):
    resource = await service.create_file(content="to-delete")
    original_delete = RepositoryFile.delete

    entered = threading.Event()
    release = threading.Event()

    def slow_delete(self):
        entered.set()
        release.wait(timeout=5)
        return original_delete(self)

    monkeypatch.setattr(RepositoryFile, "delete", slow_delete)
    task = asyncio.create_task(
        service.delete_resource_by_resource_id(resource.resource_id)
    )
    await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    release.set()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert not resource.path.exists()
    assert service.get_all_resources() == []
    assert await _read_metadata(repository_database) == {}
