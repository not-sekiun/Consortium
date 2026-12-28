import hashlib
import io
import os
import pathlib
import tarfile
import uuid
import zipfile
from datetime import UTC, datetime

import pytest

from consortium.framework.object_exceptions.repository_object_exceptions import (
    InvalidRepositoryDirectoryArchiveFileFormatError,
    RepositoryDirectoryDoesNotExistError,
    RepositoryFileDoesNotExistError,
    RepositoryResourceFileSystemError,
)
from consortium.server.objects.asset_objects import Asset
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
    RepositoryResourceRecord,
)

# What files and directories share, run for each.
_KINDS = {
    "file": (RepositoryFile, RepositoryFileDoesNotExistError),
    "directory": (RepositoryDirectory, RepositoryDirectoryDoesNotExistError),
}


@pytest.fixture(params=list(_KINDS))
def kind(request):
    return request.param


@pytest.fixture
def resource_class(kind):
    return _KINDS[kind][0]


@pytest.fixture
def source(tmp_path: pathlib.Path, kind) -> pathlib.Path:
    path = tmp_path / "source.dat"
    if kind == "file":
        path.write_text("content", encoding="utf-8")
    else:
        path.mkdir()
        (path / "inner.txt").write_text("content", encoding="utf-8")
    return path


def _content(path: pathlib.Path, kind) -> str:
    return (path / "inner.txt" if kind == "directory" else path).read_text(
        encoding="utf-8"
    )


# ---------------------------------------------------------------------------
# from_existing_path
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("copy", [False, True])
@pytest.mark.parametrize("as_string", [False, True], ids=["path", "string"])
def test_an_existing_path_is_moved_or_copied_and_keeps_its_name(
    resource_class, kind, source, tmp_path, copy, as_string
):
    target = tmp_path / "destination" / "renamed"
    target.parent.mkdir()

    resource = resource_class.from_existing_path(
        source_path=str(source) if as_string else source,
        path=str(target) if as_string else target,
        copy=copy,
    )

    assert resource.path == target
    assert resource.name == "source.dat"
    assert _content(target, kind) == "content"
    assert source.exists() is copy


# Moving takes a file and a directory alike, so without a check the resource could be read
# as neither, nor be deleted.
@pytest.mark.parametrize("copy", [False, True])
def test_an_existing_path_of_the_other_kind_is_refused_and_stays(
    kind, source, tmp_path, copy
):
    other_class = _KINDS["directory" if kind == "file" else "file"][0]
    target = tmp_path / "target"

    with pytest.raises(RepositoryResourceFileSystemError):
        other_class.from_existing_path(source_path=source, path=target, copy=copy)

    assert _content(source, kind) == "content"
    assert not target.exists()


def test_a_missing_existing_path_is_a_filesystem_error(resource_class, tmp_path):
    with pytest.raises(RepositoryResourceFileSystemError) as exc_info:
        resource_class.from_existing_path(
            source_path=tmp_path / "absent", path=tmp_path / "moved"
        )

    # A resource only tracks a path: it has no idea whether a repository is what the
    # caller is putting it into, so the failure must not claim otherwise.
    assert "repository" not in exc_info.value.detail["operation"]


# ---------------------------------------------------------------------------
# a resource missing from disk is reported as missing, not as a filesystem fault
# ---------------------------------------------------------------------------


def test_deleting_a_missing_resource_reports_it_missing(kind, tmp_path):
    resource_class, does_not_exist = _KINDS[kind]

    with pytest.raises(does_not_exist):
        resource_class(path=tmp_path / "absent").delete()


def test_file_read_missing_raises_does_not_exist(tmp_path: pathlib.Path):
    repository_file = RepositoryFile(path=tmp_path / "absent.txt")

    with pytest.raises(RepositoryFileDoesNotExistError):
        repository_file.read()


def test_file_delete_reports_real_filesystem_faults_as_such(tmp_path: pathlib.Path):
    # The catch that converts a missing resource must stay narrow: a fault that is not
    # "it is not there" has to keep reporting as a filesystem error, or callers keyed on
    # the missing case would silently swallow genuine failures. Unlinking a directory is
    # a fault of that kind on every platform.
    repository_file = RepositoryFile(path=tmp_path)

    with pytest.raises(RepositoryResourceFileSystemError):
        repository_file.delete()


# ---------------------------------------------------------------------------
# losing the check-then-act race still reports the resource as missing
# ---------------------------------------------------------------------------


def test_file_read_reports_missing_when_removed_after_the_existence_check(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    # Simulates the file being deleted between `read`'s existence check and its open.
    # Before the operation reported this condition itself, the raced case surfaced as a
    # filesystem error while the ordinary case raised the missing type, so the answer
    # depended on timing.
    repository_file = RepositoryFile(path=tmp_path / "absent.txt")
    monkeypatch.setattr(
        RepositoryFile, "exists_on_disk", property(lambda self: True), raising=False
    )

    with pytest.raises(RepositoryFileDoesNotExistError):
        repository_file.read()


def test_chunked_file_read_reports_missing_when_removed_after_the_existence_check(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    # The chunked path opens the file lazily on first iteration, so it races over a
    # wider window than the eager one and must reach the same answer.
    repository_file = RepositoryFile(path=tmp_path / "absent.txt")
    monkeypatch.setattr(
        RepositoryFile, "exists_on_disk", property(lambda self: True), raising=False
    )

    with pytest.raises(RepositoryFileDoesNotExistError):
        list(repository_file.read(chunk_size=8))


# ---------------------------------------------------------------------------
# create: content typing
# ---------------------------------------------------------------------------


def test_creating_with_no_content_makes_an_empty_resource(
    resource_class, kind, tmp_path
):
    resource = resource_class.create(path=tmp_path / "empty")

    if kind == "file":
        assert resource.path.read_text(encoding="utf-8") == ""
    else:
        assert list(resource.path.iterdir()) == []


# Content that is neither a string, bytes, a readable file object nor (for a directory)
# an archive used to be dropped silently, leaving an empty resource. A generator is the
# case that motivated this: it reads as a plausible way to supply content. The type is
# checked before anything is made, so a rejected call leaves nothing behind.
#
# A resource has a `read` of its own, but it takes no size, so reading one in chunks would
# never end. This one is empty so that a regression fails instead of filling the disk.
@pytest.mark.parametrize("content", ["generator", "integer", "resource", "asset"])
def test_unsupported_content_is_rejected_and_leaves_nothing_behind(
    resource_class, tmp_path, content
):
    path = tmp_path / "nested" / "resource"
    empty_file = RepositoryFile.create(path=tmp_path / "empty")
    contents = {
        "generator": (chunk for chunk in (b"a", b"b")),
        "integer": 1,
        "resource": empty_file,
        "asset": Asset(resource=empty_file, user_accounts_service=None),
    }

    with pytest.raises(TypeError):
        resource_class.create(path=path, content=contents[content])

    assert not path.exists()
    assert not path.parent.exists()


# ---------------------------------------------------------------------------
# a resource's name is held verbatim and is independent of its path
# ---------------------------------------------------------------------------


def test_a_name_is_held_verbatim_and_defaults_to_the_resource_id(
    resource_class, kind, tmp_path
):
    # The name is the one the resource is served and downloaded under, so nothing is
    # stripped from it, and the path it is stored at does not shape it.
    path = tmp_path / "abcd-1234"
    if kind == "file":
        path.write_text("content", encoding="utf-8")
    else:
        path.mkdir()

    named = resource_class(path=path, name="report.tar.gz")
    unnamed = resource_class(path=path)

    assert named.name == "report.tar.gz"
    assert named.to_json()["name"] == "report.tar.gz"
    assert "extension" not in named.to_json()
    assert unnamed.name == str(unnamed.resource_id)


# ---------------------------------------------------------------------------
# archive extraction pins the tar filter rather than inheriting the default
# ---------------------------------------------------------------------------


def _tar_bytes_with_member(member_name: str) -> bytes:
    buffer = io.BytesIO()
    payload = b"owned"
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name=member_name)
        info.size = len(payload)
        archive.addfile(info, io.BytesIO(payload))
    return buffer.getvalue()


def test_directory_create_rejects_a_tar_member_that_escapes_the_destination(
    tmp_path: pathlib.Path,
):
    # filter='data' is pinned at the extraction call instead of relying on the
    # interpreter default, which is version dependent.
    destination = tmp_path / "unpacked"
    archive = _tar_bytes_with_member("../escaped.txt")

    with pytest.raises(InvalidRepositoryDirectoryArchiveFileFormatError):
        RepositoryDirectory.create(
            path=destination,
            content=archive,
            archive_file_format="tar",
        )

    assert not (tmp_path / "escaped.txt").exists()


def test_directory_create_contains_an_absolute_tar_member(tmp_path: pathlib.Path):
    # The data filter strips the leading separator rather than raising, so the member
    # lands inside the destination instead of at the absolute path it asked for.
    destination = tmp_path / "unpacked_absolute"
    archive = _tar_bytes_with_member("/tmp/consortium_escaped.txt")

    repository_directory = RepositoryDirectory.create(
        path=destination,
        content=archive,
        archive_file_format="tar",
    )

    extracted = [
        path for path in repository_directory.path.rglob("*") if path.is_file()
    ]
    assert extracted == [repository_directory.path / "tmp" / "consortium_escaped.txt"]


def test_directory_create_unpacks_a_well_formed_tar(tmp_path: pathlib.Path):
    destination = tmp_path / "unpacked_ok"
    archive = _tar_bytes_with_member("inner.txt")

    repository_directory = RepositoryDirectory.create(
        path=destination,
        content=archive,
        archive_file_format="tar",
    )

    assert (repository_directory.path / "inner.txt").read_bytes() == b"owned"


def test_directory_create_unpacks_a_zip(tmp_path: pathlib.Path):
    # The zip unpacker takes no filter argument, so the format check that decides
    # whether to pass one has to keep zip working.
    destination = tmp_path / "unpacked_zip"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        archive.writestr("inner.txt", "owned")

    repository_directory = RepositoryDirectory.create(
        path=destination,
        content=buffer.getvalue(),
        archive_file_format="zip",
    )

    assert (repository_directory.path / "inner.txt").read_text() == "owned"


def _damaged_archive(archive_file_format: str) -> bytes:
    buffer = io.BytesIO()
    if archive_file_format == "zip":
        with zipfile.ZipFile(buffer, mode="w") as archive:
            archive.writestr("inner.txt", "content" * 100)
        return buffer.getvalue().replace(b"contentcontent", b"contentCONTENT", 1)
    mode = {"gztar": "w:gz", "bztar": "w:bz2", "xztar": "w:xz"}[archive_file_format]
    with tarfile.open(fileobj=buffer, mode=mode) as archive:
        for index in range(20):
            info = tarfile.TarInfo(f"{index}.bin")
            info.size = 50_000
            archive.addfile(info, io.BytesIO(os.urandom(info.size)))
    return buffer.getvalue()[:-100_000]


def _encrypted_zip() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        archive.writestr("inner.txt", "content")
    # `zipfile` cannot encrypt. This sets the flag that says a member is encrypted, in
    # its own header and in the directory at the end of the archive.
    data = bytearray(buffer.getvalue())
    data[6] |= 1
    data[data.index(b"PK\x01\x02") + 8] |= 1
    return bytes(data)


@pytest.mark.parametrize(
    ("archive_file_format", "content"),
    [
        ("zip", b"not an archive"),
        ("zip", _damaged_archive("zip")),
        ("zip", _encrypted_zip()),
        ("gztar", _damaged_archive("gztar")),
        ("bztar", _damaged_archive("bztar")),
        ("xztar", _damaged_archive("xztar")),
    ],
    ids=["other", "zip", "encrypted", "gztar", "bztar", "xztar"],
)
@pytest.mark.parametrize("stream", [False, True], ids=["bytes", "stream"])
def test_an_archive_that_cannot_be_unpacked_is_an_invalid_archive(
    tmp_path, archive_file_format, content, stream
):
    with pytest.raises(InvalidRepositoryDirectoryArchiveFileFormatError):
        RepositoryDirectory.create(
            path=tmp_path / "directory",
            content=io.BytesIO(content) if stream else content,
            archive_file_format=archive_file_format,
        )


# Unpacking a zip archive would leave this member out without an error.
@pytest.mark.parametrize("name", ["/srv/a.txt", "../a.txt", "sub/../../a.txt"])
def test_a_zip_with_a_member_outside_the_directory_is_refused_naming_it(tmp_path, name):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, mode="w") as archive:
        archive.writestr(name, b"")
        archive.writestr("b.txt", b"")

    with pytest.raises(InvalidRepositoryDirectoryArchiveFileFormatError) as exc_info:
        RepositoryDirectory.create(
            path=tmp_path / "directory",
            content=buffer.getvalue(),
            archive_file_format="zip",
        )
    assert repr(name) in exc_info.value.message
    assert "b.txt" not in exc_info.value.message


# Unpacking would drop these members, or overwrite one with another, without an error.
@pytest.mark.skipif(os.name != "nt", reason="other systems can store these names")
@pytest.mark.parametrize("archive_file_format", ["zip", "tar"])
def test_an_archive_with_names_windows_cannot_store_is_refused_naming_them(
    tmp_path, archive_file_format
):
    fine = ["./plain.txt", "sub/", "sub/README"]
    refused = ["log 10:00.txt", "a:b.txt", "what?.txt", "sub:dir/x.txt", "end.", "NUL"]
    buffer = io.BytesIO()
    if archive_file_format == "zip":
        with zipfile.ZipFile(buffer, mode="w") as archive:
            for name in [*fine, *refused, "sub/Readme"]:
                archive.writestr(name, b"")
    else:
        with tarfile.open(fileobj=buffer, mode="w") as archive:
            for name in ["./plain.txt", "sub/README", *refused, "sub/Readme"]:
                archive.addfile(tarfile.TarInfo(name))

    with pytest.raises(InvalidRepositoryDirectoryArchiveFileFormatError) as exc_info:
        RepositoryDirectory.create(
            path=tmp_path / "directory",
            content=buffer.getvalue(),
            archive_file_format=archive_file_format,
        )

    message = exc_info.value.message
    assert all(repr(name) in message for name in [*refused, "sub/Readme"])
    assert "plain.txt" not in message
    assert "sub/README" not in message


# ---------------------------------------------------------------------------
# Text, links and deletion
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("stream", [False, True], ids=["text", "stream"])
def test_line_endings_are_stored_and_read_as_given(tmp_path, stream):
    content = "#!/bin/sh\necho hi\r\n"
    file = RepositoryFile.create(
        path=tmp_path / "script",
        content=io.StringIO(content, newline="") if stream else content,
    )
    assert file.path.read_bytes() == content.encode()
    assert file.read() == content
    assert "".join(file.read(chunk_size=4)) == content

    file.write("a\n", append=True)
    assert file.path.read_bytes() == (content + "a\n").encode()


def _link_directory(link: pathlib.Path, target: pathlib.Path) -> None:
    if os.name == "nt":
        # A junction, because making a symlink on Windows takes a privilege.
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.skipif(os.name == "nt", reason="needs a symlink")
def test_a_link_to_itself_does_not_fail_the_checksum(tmp_path):
    directory = RepositoryDirectory.create(path=tmp_path / "directory")
    without_link = directory.compute_md5_checksum()
    (directory.path / "loop").symlink_to("loop")
    assert directory.compute_md5_checksum(force_checksum_refresh=True) != without_link


# An archive can hold a link to the directory it is in. Following it never ends.
def test_links_in_a_directory_are_not_followed(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "kept.txt").write_text("kept", encoding="utf-8")
    directory = RepositoryDirectory.create(path=tmp_path / "directory")
    (directory.path / "inner.txt").write_text("content", encoding="utf-8")
    without_links = directory.compute_md5_checksum()
    _link_directory(link=directory.path / "loop", target=directory.path)
    looped = directory.compute_md5_checksum()
    _link_directory(link=directory.path / "outside", target=outside)

    assert directory.size == len("content")
    assert directory.to_json()["size"] == len("content")
    assert len({without_links, looped, directory.compute_md5_checksum()}) == 3

    directory.delete()
    assert not directory.exists_on_disk
    assert (outside / "kept.txt").exists()


# Another operator can be downloading it. Windows refuses to delete an open file.
@pytest.mark.skipif(os.name != "nt", reason="other systems can delete open files")
def test_a_directory_that_is_in_use_is_deleted_whole_or_not_at_all(tmp_path):
    directory = RepositoryDirectory.create(path=tmp_path / "directory")
    for index in range(10):
        (directory.path / f"{index}.txt").write_text("content", encoding="utf-8")

    with (directory.path / "7.txt").open():
        with pytest.raises(RepositoryResourceFileSystemError):
            directory.delete()

    assert len(list(directory.path.iterdir())) == 10
    directory.delete()
    assert list(tmp_path.iterdir()) == []


def _record_for(kind, name: str = "") -> RepositoryResourceRecord:
    return RepositoryResourceRecord(
        resource_id=uuid.uuid4(),
        name=name,
        description="described",
        datetime_created=datetime(2026, 12, 1, 12, 0, tzinfo=UTC),
        is_directory=kind == "directory",
        data={"key": ["value"]},
    )


def test_a_record_round_trips_through_its_resource(resource_class, kind, tmp_path):
    record = _record_for(kind, name="report.txt")

    resource = resource_class.from_record(record=record, path=tmp_path / "stored")

    assert resource.path == tmp_path / "stored"
    assert resource.to_record() == record


def test_an_unnamed_record_is_named_after_its_resource_id(
    resource_class, kind, tmp_path
):
    record = _record_for(kind)

    resource = resource_class.from_record(record=record, path=tmp_path / "stored")

    assert resource.name == str(record.resource_id)


def test_a_record_of_the_other_kind_is_rejected(kind, tmp_path):
    other_class = RepositoryDirectory if kind == "file" else RepositoryFile

    with pytest.raises(ValueError, match="is not a"):
        other_class.from_record(record=_record_for(kind), path=tmp_path / "stored")


# ---------------------------------------------------------------------------
# RepositoryFile.compute_md5_checksum caching and invalidation
# ---------------------------------------------------------------------------


def test_file_compute_md5_checksum_computes_on_first_call_and_caches(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    payload = b"consortium payload bytes"
    expected = hashlib.md5(payload).hexdigest()
    repo_file = RepositoryFile.create(path=tmp_path / "sample", content=payload)

    assert repo_file.compute_md5_checksum() == expected
    assert repo_file.to_json(include_checksum=True)["md5_checksum"] == expected

    # Subsequent calls with an unchanged fingerprint must return the cached digest
    # without re-opening the file on disk.
    def fail_open(*args, **kwargs):
        raise AssertionError("cached checksum should not re-open the file")

    monkeypatch.setattr(pathlib.Path, "open", fail_open)
    assert repo_file.compute_md5_checksum() == expected


def test_file_compute_md5_checksum_refreshes_on_change_and_force_refresh(
    tmp_path: pathlib.Path,
):
    file_path = tmp_path / "mutable"
    repo_file = RepositoryFile.create(path=file_path, content=b"aaaa")
    assert repo_file.compute_md5_checksum() == hashlib.md5(b"aaaa").hexdigest()

    # Modifying content with a different size invalidates the fingerprint cache.
    repo_file.write(b"changed content", binary=True)
    assert (
        repo_file.compute_md5_checksum() == hashlib.md5(b"changed content").hexdigest()
    )

    # Same size and pinned mtime keeps the fingerprint identical; force refresh
    # must still re-hash the updated bytes.
    original_stat = file_path.stat()
    file_path.write_bytes(b"DIFFERENT BYTES")
    os.utime(file_path, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    assert (
        repo_file.compute_md5_checksum(force_checksum_refresh=True)
        == hashlib.md5(b"DIFFERENT BYTES").hexdigest()
    )


def test_file_compute_md5_checksum_handles_missing_then_created_and_deleted(
    tmp_path: pathlib.Path,
):
    file_path = tmp_path / "transient"
    repo_file = RepositoryFile(path=file_path)

    assert repo_file.compute_md5_checksum() is None

    file_path.write_bytes(b"appeared")
    assert repo_file.compute_md5_checksum() == hashlib.md5(b"appeared").hexdigest()

    file_path.unlink()
    assert repo_file.compute_md5_checksum() is None


def test_changing_a_serialized_resource_does_not_change_the_resource(
    resource_class, source, tmp_path
):
    resource = resource_class.from_existing_path(
        source_path=source, path=tmp_path / "stored", data={"tags": ["a"]}
    )

    resource.to_json()["data"]["tags"].append("b")

    assert resource.data == {"tags": ["a"]}
