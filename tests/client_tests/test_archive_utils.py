import asyncio
import stat
import zipfile

import pytest

from consortium.client.utils.archive_utils import (
    UnsafeArchiveError,
    extract_zip_archive_to_directory,
    resolve_download_output_path,
    sanitize_default_resource_filename,
    validate_zip_member_path,
)


def test_sanitize_default_resource_filename():
    assert sanitize_default_resource_filename("foo.txt", "res123") == "foo.txt"
    assert sanitize_default_resource_filename("../../evil.txt", "res123") == "evil.txt"
    assert (
        sanitize_default_resource_filename("..\\..\\evil.txt", "res123") == "evil.txt"
    )
    assert (
        sanitize_default_resource_filename("C:\\Windows\\evil.exe", "res123")
        == "evil.exe"
    )
    assert sanitize_default_resource_filename("", "res123") == "res123"
    assert sanitize_default_resource_filename(".", "res123") == "res123"
    assert sanitize_default_resource_filename("..", "res123") == "res123"
    assert sanitize_default_resource_filename("evil\x00.txt", "res123") == "res123"
    # Windows allows none of these, and Linux file names often have them.
    assert sanitize_default_resource_filename("a:b?c\n.png", "res123") == "a_b_c_.png"
    # Shown as `annualexe.pdf` where the text after the character is reversed.
    assert (
        sanitize_default_resource_filename("annual\u202efdp.exe", "res123")
        == "annual_u202efdp.exe"
    )
    assert sanitize_default_resource_filename("a\x9b2J", "res123") == "a_x9b2J"


def test_resolve_download_output_path(tmp_path):
    out_arg = tmp_path / "custom_out"
    assert (
        resolve_download_output_path("myres.zip", "123", False, str(out_arg), False)
        == out_arg.resolve()
    )

    p1 = resolve_download_output_path("resname", "123", False, None, False)
    assert p1.name == "resname"

    p2 = resolve_download_output_path("resname", "123", True, None, False)
    assert p2.name == "resname.zip"

    p3 = resolve_download_output_path("resname", "123", True, None, True)
    assert p3.name == "resname"


def test_validate_zip_member_path(tmp_path):
    dest = tmp_path / "dest"
    dest.mkdir()

    target = validate_zip_member_path("sub/file.txt", dest)
    assert target is not None
    assert target.is_relative_to(dest.resolve())

    assert validate_zip_member_path("", dest) is None
    assert validate_zip_member_path("./", dest) is None
    assert validate_zip_member_path(".", dest) is None
    assert validate_zip_member_path("./.", dest) is None
    assert validate_zip_member_path("././", dest) is None

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("/", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("file\x00.txt", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("../escape.txt", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("sub/../../escape.txt", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("..\\escape.txt", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("/etc/passwd", dest)

    with pytest.raises(UnsafeArchiveError):
        validate_zip_member_path("C:/evil.txt", dest)


def create_test_zip(zip_path, entries):
    with zipfile.ZipFile(zip_path, "w") as zf:
        for name, data, is_dir, external_attr in entries:
            info = zipfile.ZipInfo(name)
            # Assign raw filename after ZipInfo.__init__ so NUL-byte tests stay intact.
            info.filename = name
            if external_attr is not None:
                info.external_attr = external_attr
            if is_dir:
                zf.writestr(info, "")
            else:
                zf.writestr(info, data)


@pytest.mark.anyio
async def test_extract_valid_zip(tmp_path):
    zip_path = tmp_path / "test.zip"
    out_dir = tmp_path / "extracted"
    entries = [
        ("dir1/", b"", True, None),
        ("dir1/file1.txt", b"hello", False, None),
    ]
    create_test_zip(zip_path, entries)

    await extract_zip_archive_to_directory(zip_path, out_dir)
    assert (out_dir / "dir1" / "file1.txt").read_bytes() == b"hello"
    assert not list(tmp_path.glob(".*.extract"))


@pytest.mark.anyio
async def test_extract_unsafe_zip_rejections(tmp_path, monkeypatch):
    zip_path = tmp_path / "unsafe.zip"
    out_dir = tmp_path / "extracted"

    for bad_member in ("../escape.txt", "sub/../../escape.txt", "..\\escape.txt"):
        create_test_zip(zip_path, [(bad_member, b"bad", False, None)])
        with pytest.raises(UnsafeArchiveError):
            await extract_zip_archive_to_directory(zip_path, out_dir)
        assert not out_dir.exists()
        assert not list(tmp_path.glob(".*.extract"))

    create_test_zip(zip_path, [("/absolute.txt", b"bad", False, None)])
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)

    create_test_zip(zip_path, [("C:/evil.txt", b"bad", False, None)])
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)

    symlink_attr = stat.S_IFLNK << 16
    create_test_zip(zip_path, [("link", b"target", False, symlink_attr)])
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)

    create_test_zip(zip_path, [("safe.txt", b"bad", False, None)])
    nul_info = zipfile.ZipInfo("safe.txt")
    nul_info.filename = "file\x00.txt"
    monkeypatch.setattr(zipfile.ZipFile, "infolist", lambda _self: [nul_info])
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)
    assert not out_dir.exists()
    assert not list(tmp_path.glob(".*.extract"))


@pytest.mark.anyio
async def test_extract_overwrite_behaviors(tmp_path):
    zip_path = tmp_path / "test.zip"
    create_test_zip(zip_path, [("file.txt", b"new", False, None)])

    out_dir = tmp_path / "outdir"
    out_dir.mkdir()

    # Refuse to overwrite existing directory even with overwrite_existing_file=True.
    with pytest.raises(FileExistsError):
        await extract_zip_archive_to_directory(
            zip_path, out_dir, overwrite_existing_file=True
        )

    out_file = tmp_path / "outfile"
    out_file.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        await extract_zip_archive_to_directory(
            zip_path, out_file, overwrite_existing_file=False
        )

    await extract_zip_archive_to_directory(
        zip_path, out_file, overwrite_existing_file=True
    )
    assert out_file.is_dir()
    assert (out_file / "file.txt").read_bytes() == b"new"


@pytest.mark.anyio
async def test_extract_runs_off_event_loop(tmp_path):
    zip_path = tmp_path / "test.zip"
    out_dir = tmp_path / "extracted"
    create_test_zip(zip_path, [("file.txt", b"data", False, None)])

    async def dummy_tick():
        await asyncio.sleep(0)
        return True

    tick_task = asyncio.create_task(dummy_tick())
    await extract_zip_archive_to_directory(zip_path, out_dir)
    assert await tick_task
    assert (out_dir / "file.txt").read_bytes() == b"data"


@pytest.mark.anyio
async def test_extract_bad_zip(tmp_path):
    zip_path = tmp_path / "bad.zip"
    zip_path.write_bytes(b"not a zip file")
    out_dir = tmp_path / "extracted"

    with pytest.raises(zipfile.BadZipFile):
        await extract_zip_archive_to_directory(zip_path, out_dir)
    assert not out_dir.exists()
    assert not list(tmp_path.glob(".*.extract"))


@pytest.mark.anyio
async def test_extract_dot_and_unix_dir_mode_entries(tmp_path):
    zip_path = tmp_path / "edge.zip"
    out_dir = tmp_path / "extracted"
    dir_mode = stat.S_IFDIR << 16
    entries = [
        ("./.", b"", False, None),
        ("sub/.", b"", False, None),
        ("unixdir", b"", False, dir_mode),
        ("unixdir/file.txt", b"ok", False, None),
    ]
    create_test_zip(zip_path, entries)

    await extract_zip_archive_to_directory(zip_path, out_dir)
    assert (out_dir / "sub").is_dir()
    assert (out_dir / "unixdir").is_dir()
    assert (out_dir / "unixdir" / "file.txt").read_bytes() == b"ok"


@pytest.mark.anyio
async def test_extract_rejects_file_directory_collisions(tmp_path):
    zip_path = tmp_path / "collision.zip"
    out_dir = tmp_path / "extracted"

    create_test_zip(
        zip_path,
        [("foo", b"data", False, None), ("foo/bar.txt", b"nested", False, None)],
    )
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)
    assert not out_dir.exists()

    create_test_zip(
        zip_path,
        [("foo/", b"", True, None), ("foo", b"data", False, None)],
    )
    with pytest.raises(UnsafeArchiveError):
        await extract_zip_archive_to_directory(zip_path, out_dir)
    assert not out_dir.exists()


@pytest.mark.anyio
async def test_extract_dangling_symlink_overwrite_behavior(tmp_path):
    zip_path = tmp_path / "test.zip"
    create_test_zip(zip_path, [("file.txt", b"new", False, None)])

    link_path = tmp_path / "dangling"
    try:
        link_path.symlink_to(tmp_path / "missing_target")
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this platform")

    with pytest.raises(FileExistsError):
        await extract_zip_archive_to_directory(
            zip_path, link_path, overwrite_existing_file=False
        )
    assert link_path.is_symlink()

    await extract_zip_archive_to_directory(
        zip_path, link_path, overwrite_existing_file=True
    )
    assert not link_path.is_symlink()
    assert link_path.is_dir()
    assert (link_path / "file.txt").read_bytes() == b"new"
