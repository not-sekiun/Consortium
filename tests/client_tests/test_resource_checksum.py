import hashlib
import os
import pathlib
import shutil
import zipfile
import zlib

import pytest

from consortium.client.utils.repository_resource_command_utils import (
    archive_directory_to_file,
    compute_directory_zip_md5_candidates,
    download_resource_stream_to_file,
    verify_downloaded_resource_checksum,
)
from consortium.server.objects.repository_objects import RepositoryDirectory


async def _dummy_stream(chunks: list[bytes]):
    for chunk in chunks:
        yield chunk


@pytest.mark.anyio
async def test_download_resource_stream_to_file_checksum(tmp_path: pathlib.Path):
    output_file = tmp_path / "downloaded.bin"
    chunks = [b"hello ", b"world", b"!"]
    expected_data = b"".join(chunks)
    expected_md5 = hashlib.md5(expected_data).hexdigest()

    actual_md5 = await download_resource_stream_to_file(
        _dummy_stream(chunks),
        output_file,
    )

    assert actual_md5 == expected_md5
    assert output_file.read_bytes() == expected_data


@pytest.mark.anyio
async def test_download_resource_stream_to_file_empty(tmp_path: pathlib.Path):
    output_file = tmp_path / "empty.bin"
    chunks: list[bytes] = []
    expected_md5 = hashlib.md5(b"").hexdigest()

    actual_md5 = await download_resource_stream_to_file(
        _dummy_stream(chunks),
        output_file,
    )

    assert actual_md5 == expected_md5
    assert output_file.read_bytes() == b""


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_file(tmp_path: pathlib.Path):
    file_path = tmp_path / "test.txt"
    file_path.write_bytes(b"some content")
    h = hashlib.md5(b"some content").hexdigest()

    # Match with precomputed
    res1 = await verify_downloaded_resource_checksum(
        file_path,
        h.upper(),
        is_directory=False,
        downloaded_file_md5=h,
    )
    assert res1.matched is True
    assert res1.expected == h.lower()

    # Match computed on the fly
    res2 = await verify_downloaded_resource_checksum(
        file_path,
        h,
        is_directory=False,
    )
    assert res2.matched is True

    # Mismatch
    res3 = await verify_downloaded_resource_checksum(
        file_path,
        "wronghash",
        is_directory=False,
    )
    assert res3.matched is False
    assert res3.actual == h.lower()

    # None expected
    res4 = await verify_downloaded_resource_checksum(
        file_path,
        None,
        is_directory=False,
    )
    assert res4.matched is False
    assert res4.skipped_reason is not None


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_directory(tmp_path: pathlib.Path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "file1.txt").write_bytes(b"content 1")
    (src_dir / ".dotfile").write_bytes(b"dot content")
    sub = src_dir / "a" / "b"
    sub.mkdir(parents=True)
    (sub / "file2.txt").write_bytes(b"content 2")
    nested_empty = src_dir / "a" / "empty_nested"
    nested_empty.mkdir()
    empty_leaf = src_dir / "empty_leaf"
    empty_leaf.mkdir()

    zip_path = tmp_path / "archive"
    shutil.make_archive(str(zip_path), "zip", src_dir)
    archive_file = pathlib.Path(str(zip_path) + ".zip")

    repo_dir = RepositoryDirectory(src_dir)
    server_md5 = repo_dir.compute_md5_checksum()

    posix_cand, win_cand = compute_directory_zip_md5_candidates(archive_file)
    assert server_md5 in (posix_cand, win_cand)

    for candidate in (posix_cand, win_cand):
        res = await verify_downloaded_resource_checksum(
            archive_file,
            candidate,
            is_directory=True,
        )
        assert res.matched is True
        assert res.expected == candidate.lower()


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_completely_empty_directory(
    tmp_path: pathlib.Path,
):
    src_dir = tmp_path / "empty"
    src_dir.mkdir()

    zip_path = tmp_path / "archive_empty"
    shutil.make_archive(str(zip_path), "zip", src_dir)
    archive_file = pathlib.Path(str(zip_path) + ".zip")

    repo_dir = RepositoryDirectory(src_dir)
    server_md5 = repo_dir.compute_md5_checksum()

    res = await verify_downloaded_resource_checksum(
        archive_file,
        server_md5,
        is_directory=True,
    )
    assert res.matched is True


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_tampered(tmp_path: pathlib.Path):
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    f = src_dir / "file.txt"
    f.write_bytes(b"original")

    server_md5 = RepositoryDirectory(src_dir).compute_md5_checksum()

    f.write_bytes(b"tampered")
    zip_path = tmp_path / "archive"
    shutil.make_archive(str(zip_path), "zip", src_dir)
    archive_file = pathlib.Path(str(zip_path) + ".zip")

    res = await verify_downloaded_resource_checksum(
        archive_file,
        server_md5,
        is_directory=True,
    )
    assert res.matched is False
    assert res.expected == server_md5.lower()
    assert res.actual is not None


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_corrupt_zip(tmp_path: pathlib.Path):
    bad_file = tmp_path / "bad.zip"
    bad_file.write_bytes(b"not a zip file at all")

    res = await verify_downloaded_resource_checksum(
        bad_file,
        "1234567890abcdef1234567890abcdef",
        is_directory=True,
    )
    assert res.matched is False
    assert res.error is not None


@pytest.mark.anyio
async def test_compute_directory_zip_md5_handles_backslash_dir_entry(
    tmp_path: pathlib.Path,
):
    src_dir = tmp_path / "src"
    (src_dir / "empty_win").mkdir(parents=True)
    server_md5 = RepositoryDirectory(src_dir).compute_md5_checksum()

    archive_file = tmp_path / "backslash_dir.zip"
    with zipfile.ZipFile(archive_file, "w") as zf:
        info = zipfile.ZipInfo("empty_win\\")
        info.filename = "empty_win\\"
        zf.writestr(info, "")

    res = await verify_downloaded_resource_checksum(
        archive_file,
        server_md5,
        is_directory=True,
    )
    assert res.matched is True


@pytest.mark.anyio
async def test_verify_downloaded_resource_checksum_handles_zlib_error(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    archive_file = tmp_path / "valid_header.zip"
    with zipfile.ZipFile(archive_file, "w") as zf:
        zf.writestr("a.txt", "hello")

    def _raise_zlib(*_args, **_kwargs):
        raise zlib.error("corrupt deflate stream")

    monkeypatch.setattr(zipfile.ZipFile, "open", _raise_zlib)

    res = await verify_downloaded_resource_checksum(
        archive_file,
        "1234567890abcdef1234567890abcdef",
        is_directory=True,
    )
    assert res.matched is False
    assert res.error is not None
    assert "corrupt deflate stream" in res.error


@pytest.mark.anyio
async def test_a_directory_holding_files_dated_before_1980_can_be_archived(
    tmp_path: pathlib.Path,
):
    # 1980 is the earliest date a zip archive can hold.
    directory_path = tmp_path / "build"
    directory_path.mkdir()
    file_path = directory_path / "inner.txt"
    file_path.write_bytes(b"inner")
    os.utime(file_path, (0, 0))
    archive_file_path = tmp_path / "build.zip"

    await archive_directory_to_file(
        directory_path=directory_path, output_archive_file_path=archive_file_path
    )

    with zipfile.ZipFile(archive_file_path) as archive_file:
        assert archive_file.read("inner.txt") == b"inner"
