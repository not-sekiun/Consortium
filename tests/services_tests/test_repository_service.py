import json
import pathlib
import shutil
import uuid

import pytest

from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryMetadataFileEncodingError,
    RepositoryMetadataFileJSONError,
    RepositoryMetadataFileSchemaError,
    RepositoryMetadataFileSystemError,
    ResourceIDReservationNotFoundError,
    ResourceNotFoundError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server_services import ComponentServices, build_server_services
from consortium.server.services.repository_service import RepositoryService

# A resource name carrying non-ASCII characters. Used to pin the explicit UTF-8 encoding
# on the metadata file: under a non-UTF-8 locale default these bytes either mojibake or
# fail to decode outright.
_NON_ASCII_NAME = "wörker.txt"


def _metadata_entry(resource_id: str, name: str, is_directory: bool = False) -> dict:
    return {
        "resource_id": resource_id,
        "name": name,
        "description": "",
        "size": None,
        "exists_on_disk": True,
        "md5_checksum": None,
        "datetime_created": "2024-01-01T00:00:00",
        "datetime_modified": "2024-01-01T00:00:00",
        "is_directory": is_directory,
        "data": {},
    }


def _raise_oserror(*args, **kwargs):
    # Stands in for the residual `OSError` family (ENOSPC, EIO) that no pre-flight check
    # can rule out.
    raise OSError(5, "Input/output error")


@pytest.fixture
def repo_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    d = tmp_path / "repo"
    d.mkdir()
    return d


@pytest.fixture
def service(repo_dir: pathlib.Path) -> RepositoryService:
    return RepositoryService(repository_directory_path=repo_dir)


# ---------------------------------------------------------------------------
# load_repository_metadata - no file yet (creates empty metadata file)
# ---------------------------------------------------------------------------


def test_load_repository_metadata_creates_metadata_file_when_absent(
    service: RepositoryService, repo_dir: pathlib.Path
):
    assert not (repo_dir / ".repository.json").exists()
    service.load_repository_metadata()
    assert (repo_dir / ".repository.json").exists()


def test_load_repository_metadata_empty_metadata_leaves_resources_empty(
    service: RepositoryService,
):
    service.load_repository_metadata()
    assert service.get_all_resources() == []


# ---------------------------------------------------------------------------
# load_repository_metadata - invalid JSON
# ---------------------------------------------------------------------------


def test_load_repository_metadata_invalid_json_raises(
    service: RepositoryService, repo_dir: pathlib.Path
):
    (repo_dir / ".repository.json").write_text("not json {{{{")
    with pytest.raises(RepositoryMetadataFileJSONError):
        service.load_repository_metadata()


# ---------------------------------------------------------------------------
# load_repository_metadata - invalid schema
# ---------------------------------------------------------------------------


def test_load_repository_metadata_invalid_schema_raises(
    service: RepositoryService, repo_dir: pathlib.Path
):
    # Write valid JSON but that doesn't match the schema (value is string not object)
    (repo_dir / ".repository.json").write_text(json.dumps({"abc123": "not an object"}))
    with pytest.raises(RepositoryMetadataFileSchemaError):
        service.load_repository_metadata()


# ---------------------------------------------------------------------------
# load_repository_metadata - unsynced resource (on-disk file missing)
# ---------------------------------------------------------------------------


def test_load_repository_metadata_drops_missing_file(
    service: RepositoryService, repo_dir: pathlib.Path
):
    resource_id = str(uuid.uuid4())
    metadata = {resource_id: _metadata_entry(resource_id, "missing_file.txt")}
    (repo_dir / ".repository.json").write_text(json.dumps(metadata))
    service.load_repository_metadata()
    assert service.get_all_resources() == []
    assert json.loads((repo_dir / ".repository.json").read_text()) == {}


# ---------------------------------------------------------------------------
# load_repository_metadata - loads valid files from metadata
# ---------------------------------------------------------------------------


def test_load_repository_metadata_loads_file_resource(
    service: RepositoryService, repo_dir: pathlib.Path
):
    # First create a file through the service so metadata is saved correctly
    f = service.create_file(content="hello", name="hello.txt")
    resource_id = str(f.resource_id)

    # Re-create the service and reload
    svc2 = RepositoryService(repository_directory_path=repo_dir)
    svc2.load_repository_metadata()
    resources = svc2.get_all_resources()
    assert len(resources) == 1
    assert str(resources[0].resource_id) == resource_id


def test_load_repository_metadata_loads_directory_resource(
    service: RepositoryService, repo_dir: pathlib.Path
):
    d = service.create_directory(name="mydir")
    resource_id = str(d.resource_id)

    svc2 = RepositoryService(repository_directory_path=repo_dir)
    svc2.load_repository_metadata()
    resources = svc2.get_all_resources()
    assert len(resources) == 1
    assert str(resources[0].resource_id) == resource_id


# ---------------------------------------------------------------------------
# Creating, adding, finding and deleting resources, for files and directories alike
# ---------------------------------------------------------------------------


@pytest.fixture(params=["file", "directory"])
def kind(request):
    return request.param


def _create(service, kind, **kwargs):
    if kind == "file":
        return service.create_file(content=kwargs.pop("content", "data"), **kwargs)
    return service.create_directory(**kwargs)


def _source(tmp_path, kind, name="source"):
    source = tmp_path / name
    if kind == "file":
        source.write_text("hello")
    else:
        source.mkdir()
        (source / "inner.txt").write_text("hello")
    return source


def _add(service, kind, **kwargs):
    return getattr(service, f"add_{kind}")(**kwargs)


def test_created_resources_are_stored_under_their_id_and_recorded(
    service: RepositoryService, repo_dir: pathlib.Path, kind
):
    resource = _create(service, kind, name="archive.tar.gz")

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
    assert list(json.loads((repo_dir / ".repository.json").read_text())) == [
        str(resource.resource_id)
    ]


def test_binary_file_content_is_stored(service: RepositoryService):
    assert service.create_file(content=b"\x00\x01\x02").path.read_bytes() == (
        b"\x00\x01\x02"
    )


@pytest.mark.parametrize("copy", [False, True])
@pytest.mark.parametrize("as_string", [False, True], ids=["path", "string"])
def test_added_resources_move_or_copy_the_source_and_keep_its_name(
    service: RepositoryService, tmp_path: pathlib.Path, kind, copy, as_string
):
    source = _source(tmp_path, kind, name="original.dat")

    resource = _add(service, kind, path=str(source) if as_string else source, copy=copy)

    assert source.exists() is copy
    assert resource.path.exists()
    assert resource.name == "original.dat"
    assert resource.path.name == str(resource.resource_id)


@pytest.mark.parametrize("operation", ["create", "add"])
def test_a_resource_id_must_be_reserved_before_use(
    service: RepositoryService, tmp_path: pathlib.Path, kind, operation
):
    def _make(resource_id):
        if operation == "create":
            return _create(service, kind, resource_id=resource_id)
        return _add(
            service,
            kind,
            path=_source(tmp_path, kind, str(resource_id)),
            resource_id=resource_id,
        )

    reserved = service.reserve_resource_id()
    assert isinstance(reserved, uuid.UUID)
    assert str(_make(reserved).resource_id) == str(reserved)
    with pytest.raises(ResourceIDReservationNotFoundError):
        _make(uuid.uuid4())


def test_adding_a_missing_source_is_a_resource_error(
    service: RepositoryService, tmp_path: pathlib.Path, kind
):
    # Placement failures keep the object layer's resource error.
    with pytest.raises(RepositoryResourceFileSystemError):
        _add(service, kind, path=tmp_path / "does_not_exist")


@pytest.mark.parametrize("already_gone", [False, True])
def test_deleted_resources_are_gone(service: RepositoryService, kind, already_gone):
    # A resource already removed from disk still deletes: refusing would leave its record
    # permanently undeletable.
    resource = _create(service, kind)
    if already_gone:
        if kind == "file":
            resource.path.unlink()
        else:
            shutil.rmtree(resource.path)

    service.delete_resource_by_resource_id(resource_id=str(resource.resource_id))

    assert service.get_all_resources() == []
    assert not resource.path.exists()
    for lookup in (
        service.get_resource_by_resource_id,
        service.delete_resource_by_resource_id,
    ):
        with pytest.raises(ResourceNotFoundError):
            lookup(resource_id=str(resource.resource_id))


# ---------------------------------------------------------------------------
# update_resource_by_resource_id
# ---------------------------------------------------------------------------


def test_update_resource_name_is_recorded_verbatim_and_renames_nothing_on_disk(
    service: RepositoryService,
):
    f = service.create_file(content="data", name="report.txt")
    stored_path = f.path

    updated = service.update_resource_by_resource_id(
        resource_id=f.resource_id, name="notes.md"
    )

    # A rename is metadata only. The name is taken exactly as given, including an
    # extension that says nothing about the file's actual content, and the file itself
    # stays where it is.
    assert updated.name == "notes.md"
    assert updated.path == stored_path
    assert stored_path.exists()


# ---------------------------------------------------------------------------
# persisted metadata shape
# ---------------------------------------------------------------------------


def test_saved_metadata_records_the_whole_name_and_no_extension(
    service: RepositoryService, repo_dir: pathlib.Path
):
    f = service.create_file(content="data", name="report.tar.gz")

    entry = json.loads((repo_dir / ".repository.json").read_text())[str(f.resource_id)]

    assert entry["name"] == "report.tar.gz"
    assert "extension" not in entry


def test_saved_metadata_reloads_after_a_round_trip(
    service: RepositoryService, repo_dir: pathlib.Path
):
    f = service.create_file(content="data", name="report.tar.gz")

    reloaded = RepositoryService(repository_directory_path=repo_dir)
    reloaded.load_repository_metadata()

    resource = reloaded.get_resource_by_resource_id(resource_id=f.resource_id)
    assert resource.name == "report.tar.gz"
    assert resource.path.name == str(f.resource_id)


def test_load_repository_metadata_falls_back_to_the_resource_id_for_an_unnamed_entry(
    service: RepositoryService, repo_dir: pathlib.Path
):
    # An entry recording a null name still has to load as something servable, so the
    # resource ID the object already fell back to is kept rather than overwritten.
    resource_id = str(uuid.uuid4())
    (repo_dir / resource_id).write_text("content")
    entry = _metadata_entry(resource_id, "unused")
    entry["name"] = None
    (repo_dir / ".repository.json").write_text(json.dumps({resource_id: entry}))

    service.load_repository_metadata()

    assert service.get_all_resources()[0].name == resource_id


# ---------------------------------------------------------------------------
# metadata file encoding
# ---------------------------------------------------------------------------


def test_load_repository_metadata_decodes_utf8_names(
    service: RepositoryService, repo_dir: pathlib.Path
):
    # Written with `ensure_ascii=False` so the non-ASCII name lands in the file as real
    # UTF-8 bytes rather than as `\uXXXX` escapes. This is what a hand-edited or
    # externally written metadata file looks like, and it is the case that regresses if
    # the read stops pinning the encoding: under a cp1252 default these bytes decode to
    # mojibake instead of raising.
    resource_id = str(uuid.uuid4())
    resource_path = repo_dir / resource_id
    resource_path.write_text("content")
    metadata = {resource_id: _metadata_entry(resource_id, _NON_ASCII_NAME)}
    (repo_dir / ".repository.json").write_text(
        json.dumps(metadata, ensure_ascii=False), encoding="utf-8"
    )

    service.load_repository_metadata()

    assert service.get_all_resources()[0].name == _NON_ASCII_NAME


def test_metadata_round_trips_non_ascii_names(
    service: RepositoryService, repo_dir: pathlib.Path
):
    service.create_file(content="hello", name=_NON_ASCII_NAME)

    reloaded = RepositoryService(repository_directory_path=repo_dir)
    reloaded.load_repository_metadata()

    assert reloaded.get_all_resources()[0].name == _NON_ASCII_NAME


def test_load_repository_metadata_invalid_utf8_raises_encoding_error(
    service: RepositoryService, repo_dir: pathlib.Path
):
    # A decode failure must be reported as its own condition rather than escaping as a
    # raw `UnicodeDecodeError` or being misreported as a JSON syntax error: the bytes
    # never became text, so the file was never parsed.
    (repo_dir / ".repository.json").write_bytes(b'{"\xff\xfe": {}}')

    with pytest.raises(RepositoryMetadataFileEncodingError):
        service.load_repository_metadata()


# ---------------------------------------------------------------------------
# filesystem errors: metadata vs resource
# ---------------------------------------------------------------------------


def test_save_repository_metadata_filesystem_error_is_metadata_scoped(
    service: RepositoryService, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(pathlib.Path, "open", _raise_oserror)

    with pytest.raises(RepositoryMetadataFileSystemError):
        service.save_repository_metadata()


def test_load_repository_metadata_filesystem_error_is_metadata_scoped(
    service: RepositoryService, monkeypatch: pytest.MonkeyPatch
):
    service.save_repository_metadata()
    monkeypatch.setattr(pathlib.Path, "open", _raise_oserror)

    with pytest.raises(RepositoryMetadataFileSystemError):
        service.load_repository_metadata()


# ---------------------------------------------------------------------------
# load_repository_metadata(reconcile=False) and ServerServices exposure
# ---------------------------------------------------------------------------


def test_load_repository_metadata_non_reconciling_does_not_create_file(
    service: RepositoryService, repo_dir: pathlib.Path
):
    service.load_repository_metadata(reconcile=False)

    assert not (repo_dir / ".repository.json").exists()
    assert service.get_all_resources() == []


def test_load_repository_metadata_non_reconciling_retains_missing_records(
    service: RepositoryService, repo_dir: pathlib.Path
):
    present = service.create_file(content="ok", name="present.txt")
    missing = service.create_file(content="gone", name="missing.txt")
    missing.path.unlink()
    before = (repo_dir / ".repository.json").read_bytes()

    inspector = RepositoryService(repository_directory_path=repo_dir)
    inspector.load_repository_metadata(reconcile=False)

    resources_by_id = {str(r.resource_id): r for r in inspector.get_all_resources()}
    assert set(resources_by_id) == {str(present.resource_id), str(missing.resource_id)}
    assert resources_by_id[str(present.resource_id)].exists_on_disk is True
    assert resources_by_id[str(missing.resource_id)].exists_on_disk is False
    assert resources_by_id[str(missing.resource_id)].size is None
    assert resources_by_id[str(missing.resource_id)].datetime_modified is None
    assert (repo_dir / ".repository.json").read_bytes() == before


def test_load_repository_metadata_non_reconciling_raises_on_corrupt_json(
    service: RepositoryService, repo_dir: pathlib.Path
):
    (repo_dir / ".repository.json").write_text("{corrupt", encoding="utf-8")

    with pytest.raises(RepositoryMetadataFileJSONError):
        service.load_repository_metadata(reconcile=False)


def test_delete_after_non_reconciling_load_preserves_unrelated_missing_record(
    service: RepositoryService, repo_dir: pathlib.Path
):
    target = service.create_file(content="delete-me", name="target.txt")
    unrelated_missing = service.create_file(content="keep-record", name="missing.txt")
    unrelated_missing.path.unlink()

    inspector = RepositoryService(repository_directory_path=repo_dir)
    inspector.load_repository_metadata(reconcile=False)
    inspector.delete_resource_by_resource_id(resource_id=target.resource_id)

    persisted = json.loads((repo_dir / ".repository.json").read_text(encoding="utf-8"))
    assert list(persisted) == [str(unrelated_missing.resource_id)]


def test_build_server_services_exposes_repository_services(tmp_path: pathlib.Path):
    services = build_server_services(
        server_config=ServerConfigModel(),
        logging_config=LoggingConfigModel(level="CRITICAL"),
        server_data_directory=tmp_path,
    )

    for kind in ("payloads", "assets", "artifacts"):
        repository_service = getattr(services, f"{kind}_repository_service")
        assert isinstance(repository_service, RepositoryService)
        assert (
            getattr(services, f"{kind}_service")._repository_service
            is repository_service
        )
        assert (
            f"{kind}_repository_service" not in ComponentServices.__dataclass_fields__
        )
