from __future__ import annotations

import io
import pathlib
import zipfile
from argparse import Namespace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.client.commands.resource_management_commands.artifact import (
    ArtifactCommand,
)
from consortium.client.commands.resource_management_commands.asset import AssetCommand
from consortium.client.commands.resource_management_commands.payload import (
    PayloadCommand,
)
from consortium.client.repl_interface.autocompletes import Autocomplete


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _make_context(rest_api: AsyncMock, parsed_args: Namespace | None = None):
    return SimpleNamespace(
        client_session=SimpleNamespace(rest_api=rest_api),
        parsed_args=parsed_args,
    )


def test_asset_parser_and_autocompletes():
    cmd = AssetCommand()
    assert cmd.name == "asset"
    assert "upload" in cmd.parser._subparsers._group_actions[0].choices
    info_actions = (
        cmd.parser._subparsers._group_actions[0].choices["info"]._option_string_actions
    )
    assert "-v" not in info_actions
    assert "--verbose" not in info_actions
    assert cmd.autocompletes["upload"] is not None
    assert set(cmd.autocompletes) == {
        "list",
        "info",
        "upload",
        "download",
        "rename",
        "describe",
        "remove",
    }
    assert cmd.autocompletes["info"] == {Autocomplete.ASSET_ID: None}


def test_artifact_parser_and_autocompletes():
    cmd = ArtifactCommand()
    assert cmd.name == "artifact"
    info_parser = cmd.parser._subparsers._group_actions[0].choices["info"]
    assert "-v" in info_parser._option_string_actions
    assert "--verbose" in info_parser._option_string_actions
    assert set(cmd.autocompletes) == {
        "list",
        "info",
        "download",
        "rename",
        "describe",
        "remove",
    }
    assert cmd.autocompletes["info"] == {Autocomplete.ARTIFACT_ID: None}


def test_payload_parser_and_autocompletes():
    cmd = PayloadCommand()
    assert cmd.name == "payload"
    info_parser = cmd.parser._subparsers._group_actions[0].choices["info"]
    assert "-v" in info_parser._option_string_actions
    assert "--verbose" in info_parser._option_string_actions
    assert set(cmd.autocompletes) == {
        "list",
        "info",
        "download",
        "rename",
        "describe",
        "remove",
    }
    assert cmd.autocompletes["info"] == {Autocomplete.PAYLOAD_ID: None}


@pytest.mark.anyio
async def test_asset_commands_execution():
    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    # list
    rest_api.get_all_assets.return_value = [
        {
            "resource_id": "123e4567-e89b-12d3-a456-426614174000",
            "name": "test_asset",
            "size": 100,
            "is_directory": False,
            "datetime_created": "2026-01-01T00:00:00Z",
            "data": {
                "user_account": {"username": "admin", "role": "admin"},
                "resolved_user_account": {"user_account_id": "999"},
            },
        }
    ]
    context.parsed_args = Namespace(sub_command="list")
    await cmd.run(context)
    rest_api.get_all_assets.assert_awaited_once()

    # info
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "123e4567-e89b-12d3-a456-426614174000",
        "name": "test_asset",
        "description": "desc",
        "size": 100,
        "exists_on_disk": True,
        "md5_checksum": "abc",
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": False,
        "data": {
            "user_account": {"username": "admin", "role": "admin"},
            "resolved_user_account": {"user_account_id": "999"},
        },
    }
    context.parsed_args = Namespace(
        sub_command="info", resource_id=["123e4567-e89b-12d3-a456-426614174000"]
    )
    await cmd.run(context)

    # rename
    context.parsed_args = Namespace(
        sub_command="rename",
        resource_id=["123e4567-e89b-12d3-a456-426614174000"],
        name=["new_name"],
    )
    await cmd.run(context)
    rest_api.update_asset_by_resource_id.assert_awaited_once()

    # describe
    context.parsed_args = Namespace(
        sub_command="describe",
        resource_id=["123e4567-e89b-12d3-a456-426614174000"],
        description=["new_desc"],
    )
    await cmd.run(context)

    # remove
    context.parsed_args = Namespace(
        sub_command="remove", resource_id=["123e4567-e89b-12d3-a456-426614174000"]
    )
    await cmd.run(context)
    rest_api.delete_asset_by_resource_id.assert_awaited_once()


@pytest.mark.anyio
async def test_artifact_commands_execution():
    cmd = ArtifactCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    rest_api.get_artifact_by_resource_id.return_value = {
        "resource_id": "123e4567-e89b-12d3-a456-426614174000",
        "name": "test_artifact",
        "description": "desc",
        "size": None,
        "exists_on_disk": True,
        "md5_checksum": "abc",
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": False,
        "data": {
            "agent": {"name": "agent1", "agent_id": "111", "agent_type": "type1"},
            "resolved_agent": None,
        },
    }
    context.parsed_args = Namespace(
        sub_command="info",
        resource_id=["123e4567-e89b-12d3-a456-426614174000"],
        verbose=True,
    )
    await cmd.run(context)


@pytest.mark.anyio
async def test_payload_commands_execution():
    cmd = PayloadCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    rest_api.get_payload_by_resource_id.return_value = {
        "resource_id": "123e4567-e89b-12d3-a456-426614174000",
        "name": "test_payload",
        "description": "desc",
        "size": 50,
        "exists_on_disk": True,
        "md5_checksum": "abc",
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": False,
        "data": {
            "build_parameters": {"param1": "val1"},
            "agent_template": {"label": "lbl", "name": "nam"},
            "resolved_agent_template": {
                "agent_template_id": "t1",
                "label": "lbl",
                "name": "nam",
                "description": "template desc",
                "version": "1.0.0",
                "compatible_framework_version": "0.1.0",
                "authors": ["author"],
                "agent_type": {"name": "typeA"},
                "compatible_listener_types": ["http"],
                "options": {"opt1": {"option_type": "str", "description": "d"}},
            },
        },
    }
    context.parsed_args = Namespace(
        sub_command="info",
        resource_id=["123e4567-e89b-12d3-a456-426614174000"],
        verbose=True,
    )
    await cmd.run(context)


@pytest.mark.anyio
async def test_resource_commands_missing_resolutions_and_mutations():
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    asset_cmd = AssetCommand()
    rest_api.get_all_assets.return_value = [
        {
            "resource_id": "a1",
            "name": "deleted_owner_asset",
            "size": None,
            "is_directory": True,
            "datetime_created": "2026-01-01T00:00:00Z",
            "data": {
                "user_account": {"username": "gone", "role": "operator"},
                "resolved_user_account": None,
            },
        }
    ]
    context.parsed_args = Namespace(sub_command="list")
    await asset_cmd.run(context)

    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "a1",
        "name": "deleted_owner_asset",
        "description": "desc",
        "size": None,
        "exists_on_disk": False,
        "md5_checksum": None,
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": True,
        "data": {
            "user_account": {"username": "gone", "role": "operator"},
            "resolved_user_account": None,
        },
    }
    context.parsed_args = Namespace(sub_command="info", resource_id=["a1"])
    await asset_cmd.run(context)

    artifact_cmd = ArtifactCommand()
    rest_api.get_all_artifacts.return_value = []
    context.parsed_args = Namespace(sub_command="list")
    await artifact_cmd.run(context)
    rest_api.get_all_artifacts.assert_awaited_once()

    rest_api.get_artifact_by_resource_id.return_value = {
        "resource_id": "ar1",
        "name": "art",
        "description": "d",
        "size": 10,
        "exists_on_disk": True,
        "md5_checksum": "m",
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": False,
        "data": {"agent": None, "resolved_agent": None},
    }
    context.parsed_args = Namespace(
        sub_command="rename", resource_id=["ar1"], name=["new_art"]
    )
    await artifact_cmd.run(context)
    rest_api.update_artifact_by_resource_id.assert_awaited_once_with(
        resource_id="ar1", new_artifact_attributes={"name": "new_art"}
    )

    payload_cmd = PayloadCommand()
    rest_api.get_all_payloads.return_value = [
        {
            "resource_id": "p1",
            "name": "p",
            "size": 10,
            "is_directory": False,
            "datetime_created": "2026-01-01T00:00:00Z",
            "data": {"resolved_agent_template": None},
        }
    ]
    context.parsed_args = Namespace(sub_command="list")
    await payload_cmd.run(context)
    rest_api.get_all_payloads.assert_awaited_once()

    rest_api.get_payload_by_resource_id.return_value = {
        "resource_id": "p1",
        "name": "p",
        "description": "d",
        "size": 10,
        "exists_on_disk": True,
        "md5_checksum": "m",
        "datetime_created": "2026-01-01T00:00:00Z",
        "datetime_modified": "2026-01-01T00:00:00Z",
        "is_directory": False,
        "data": {
            "build_parameters": {},
            "agent_template": {"label": "lbl", "name": "nam"},
            "resolved_agent_template": None,
        },
    }
    context.parsed_args = Namespace(
        sub_command="info", resource_id=["p1"], verbose=False
    )
    await payload_cmd.run(context)
    context.parsed_args = Namespace(
        sub_command="info", resource_id=["p1"], verbose=True
    )
    await payload_cmd.run(context)

    context.parsed_args = Namespace(
        sub_command="describe", resource_id=["p1"], description=["new_d"]
    )
    await payload_cmd.run(context)
    rest_api.update_payload_by_resource_id.assert_awaited_once_with(
        resource_id="p1", new_payload_attributes={"description": "new_d"}
    )
    context.parsed_args = Namespace(sub_command="remove", resource_id=["p1"])
    await payload_cmd.run(context)
    rest_api.delete_payload_by_resource_id.assert_awaited_once_with(resource_id="p1")


@pytest.mark.anyio
async def test_resource_download_and_asset_upload(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    async def stream_file():
        yield b"payload-bytes"

    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_file()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "a1",
        "name": "sample.bin",
        "size": 13,
        "is_directory": False,
        "md5_checksum": "022556c2a8c324cb78791db5f1dc213e",
    }

    target_file = tmp_path / "sample.bin"
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["a1"],
        output=str(target_file),
        overwrite=False,
        decompress=False,
        skip_checksum=False,
    )
    await cmd.run(context)
    assert target_file.read_bytes() == b"payload-bytes"

    # Existing file without --overwrite should not download again.
    rest_api.download_asset_by_resource_id.reset_mock()
    target_file.write_bytes(b"existing")
    await cmd.run(context)
    rest_api.download_asset_by_resource_id.assert_not_called()
    assert target_file.read_bytes() == b"existing"

    # Existing file with --overwrite replaces content.
    context.parsed_args.overwrite = True
    await cmd.run(context)
    assert target_file.read_bytes() == b"payload-bytes"

    # Existing directory cannot be overwritten even with --overwrite.
    target_dir = tmp_path / "existing_dir"
    target_dir.mkdir()
    rest_api.download_asset_by_resource_id.reset_mock()
    context.parsed_args.output = str(target_dir)
    await cmd.run(context)
    rest_api.download_asset_by_resource_id.assert_not_called()

    # Upload missing path does not call upload_asset.
    context.parsed_args = Namespace(
        sub_command="upload",
        asset_path=[str(tmp_path / "missing.txt")],
        name=None,
        description="",
    )
    await cmd.run(context)
    rest_api.upload_asset.assert_not_called()

    # Upload file calls upload_asset with is_directory=False.
    upload_file = tmp_path / "upload.txt"
    upload_file.write_bytes(b"abc")
    rest_api.upload_asset.return_value = {"name": "upload.txt", "resource_id": "u1"}
    context.parsed_args = Namespace(
        sub_command="upload",
        asset_path=[str(upload_file)],
        name=None,
        description="file desc",
    )
    await cmd.run(context)
    assert rest_api.upload_asset.call_args.kwargs["is_directory"] is False

    # Upload directory calls upload_asset with is_directory=True.
    upload_dir = tmp_path / "upload_dir"
    upload_dir.mkdir()
    (upload_dir / "inner.txt").write_bytes(b"xyz")
    rest_api.upload_asset.reset_mock()
    rest_api.upload_asset.return_value = {"name": "upload_dir", "resource_id": "u2"}
    context.parsed_args = Namespace(
        sub_command="upload",
        asset_path=[str(upload_dir)],
        name=None,
        description="dir desc",
    )
    await cmd.run(context)
    assert rest_api.upload_asset.call_args.kwargs["is_directory"] is True


@pytest.mark.parametrize(
    "command_cls",
    [AssetCommand, ArtifactCommand, PayloadCommand],
)
def test_download_parser_skip_checksum(command_cls):
    cmd = command_cls()
    parsed = cmd.parser.parse_args(["download", "123", "--skip-checksum"])
    assert parsed.skip_checksum is True


@pytest.mark.anyio
async def test_file_download_checksum_handling(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    async def stream_file():
        yield b"hello"

    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_file()
    )
    expected_hello_md5 = "5d41402abc4b2a76b9719d911017c592"

    # 1. Matching MD5
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "a1",
        "name": "file.txt",
        "size": 5,
        "is_directory": False,
        "md5_checksum": expected_hello_md5,
    }
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["a1"],
        output=None,
        overwrite=True,
        decompress=False,
        skip_checksum=False,
    )
    await cmd.run(context)
    out = capsys.readouterr().out
    assert (tmp_path / "file.txt").read_bytes() == b"hello"
    assert f"Verified MD5 checksum ({expected_hello_md5})" in out
    assert "[!]" not in out

    # 2. Mismatched MD5 keeps file and warns with expected & actual digests
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "a1",
        "name": "file.txt",
        "size": 5,
        "is_directory": False,
        "md5_checksum": "00000000000000000000000000000000",
    }
    await cmd.run(context)
    out = capsys.readouterr().out
    assert (tmp_path / "file.txt").read_bytes() == b"hello"
    assert "MD5 checksum mismatch" in out
    assert "00000000000000000000000000000000" in out
    assert expected_hello_md5 in out

    # 3. Skip checksum with mismatch emits no warning
    context.parsed_args.skip_checksum = True
    await cmd.run(context)
    out = capsys.readouterr().out
    assert (tmp_path / "file.txt").exists()
    assert "[!]" not in out
    assert "Verified MD5 checksum" not in out

    # 4. None MD5 keeps file and warns that checksum was not provided
    context.parsed_args.skip_checksum = False
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "a1",
        "name": "file.txt",
        "size": 5,
        "is_directory": False,
        "md5_checksum": None,
    }
    await cmd.run(context)
    out = capsys.readouterr().out
    assert (tmp_path / "file.txt").exists()
    assert "Skipping MD5 checksum verification" in out


@pytest.mark.anyio
async def test_directory_download_and_decompress(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    from consortium.server.objects.repository_objects import RepositoryDirectory

    monkeypatch.chdir(tmp_path)
    src_dir = tmp_path / "src_dir"
    src_dir.mkdir()
    (src_dir / "test.txt").write_bytes(b"content")
    expected_dir_md5 = RepositoryDirectory(src_dir).compute_md5_checksum()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(src_dir / "test.txt", arcname="test.txt")
    zip_bytes = zip_buf.getvalue()

    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    async def stream_zip():
        yield zip_bytes

    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_zip()
    )

    # Directory download without decompress writes dir1.zip and verifies directory MD5
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "d1",
        "name": "dir1",
        "size": len(zip_bytes),
        "is_directory": True,
        "md5_checksum": expected_dir_md5,
    }
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["d1"],
        output=None,
        overwrite=True,
        decompress=False,
        skip_checksum=False,
    )
    await cmd.run(context)
    out = capsys.readouterr().out
    assert (tmp_path / "dir1.zip").exists()
    assert f"Verified MD5 checksum ({expected_dir_md5})" in out

    # Directory download WITH decompress extracts to dir1, removes temp zip, verifies MD5
    (tmp_path / "dir1.zip").unlink()
    context.parsed_args.decompress = True
    context.parsed_args.overwrite = True
    await cmd.run(context)
    out = capsys.readouterr().out
    assert not (tmp_path / "dir1.zip").exists()
    assert not list(tmp_path.glob(".*.zip"))
    assert (tmp_path / "dir1").is_dir()
    assert (tmp_path / "dir1" / "test.txt").read_bytes() == b"content"
    assert f"Verified MD5 checksum ({expected_dir_md5})" in out

    # Existing destination directory refuses download even with --overwrite
    rest_api.download_asset_by_resource_id.reset_mock()
    await cmd.run(context)
    out = " ".join(capsys.readouterr().out.split())
    rest_api.download_asset_by_resource_id.assert_not_called()
    assert "directory already exists" in out


@pytest.mark.anyio
async def test_directory_download_zip_slip(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("../evil.txt", "evil")
    zip_bytes = zip_buf.getvalue()

    async def stream_zip():
        yield zip_bytes

    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_zip()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "d2",
        "name": "dir2",
        "size": len(zip_bytes),
        "is_directory": True,
        "md5_checksum": None,
    }
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["d2"],
        output=None,
        overwrite=True,
        decompress=True,
        skip_checksum=True,
    )
    await cmd.run(context)
    out = " ".join(capsys.readouterr().out.split())
    assert "Failed to decompress asset" in out
    assert not (tmp_path / "dir2").exists()
    assert not (tmp_path / "evil.txt").exists()
    assert not list(tmp_path.glob(".*"))


@pytest.mark.parametrize(
    ("command_cls", "get_method", "download_method"),
    [
        (AssetCommand, "get_asset_by_resource_id", "download_asset_by_resource_id"),
        (
            ArtifactCommand,
            "get_artifact_by_resource_id",
            "download_artifact_by_resource_id",
        ),
        (
            PayloadCommand,
            "get_payload_by_resource_id",
            "download_payload_by_resource_id",
        ),
    ],
)
@pytest.mark.anyio
async def test_all_resource_commands_share_download_checksum_and_decompress(
    tmp_path: pathlib.Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
    command_cls,
    get_method: str,
    download_method: str,
):
    from consortium.server.objects.repository_objects import RepositoryDirectory

    monkeypatch.chdir(tmp_path)
    src_dir = tmp_path / "source"
    src_dir.mkdir()
    (src_dir / "nested.txt").write_bytes(b"ok")
    expected_dir_md5 = RepositoryDirectory(src_dir).compute_md5_checksum()

    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.write(src_dir / "nested.txt", arcname="nested.txt")
    zip_bytes = zip_buf.getvalue()

    async def stream_zip():
        yield zip_bytes

    rest_api = AsyncMock()
    getattr(rest_api, get_method).return_value = {
        "resource_id": "r1",
        "name": "bundle",
        "size": len(zip_bytes),
        "is_directory": True,
        "md5_checksum": expected_dir_md5,
    }
    setattr(
        rest_api,
        download_method,
        MagicMock(side_effect=lambda resource_id: stream_zip()),
    )

    cmd = command_cls()
    parsed = cmd.parse_arguments(["download", "r1", "--decompress"])
    context = _make_context(rest_api, parsed_args=parsed)
    await cmd.run(context)
    out = capsys.readouterr().out
    assert f"Verified MD5 checksum ({expected_dir_md5})" in out
    assert (tmp_path / "bundle" / "nested.txt").read_bytes() == b"ok"
    assert not (tmp_path / "bundle.zip").exists()


@pytest.mark.parametrize(
    ("command_cls", "expected_phrase"),
    [
        (AssetCommand, "an asset directory"),
        (ArtifactCommand, "an artifact directory"),
        (PayloadCommand, "a payload directory"),
    ],
)
def test_download_epilog_uses_correct_article(command_cls, expected_phrase: str):
    cmd = command_cls()
    download_parser = cmd.parser._subparsers._group_actions[0].choices["download"]
    assert expected_phrase in (download_parser.epilog or "")


@pytest.mark.anyio
async def test_decompress_corrupt_zip_does_not_claim_kept_and_cleans_up(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    cmd = AssetCommand()
    rest_api = AsyncMock()
    context = _make_context(rest_api)

    async def stream_bad_zip():
        yield b"not a zip archive"

    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_bad_zip()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "d_bad",
        "name": "corrupt_dir",
        "size": 17,
        "is_directory": True,
        "md5_checksum": "00000000000000000000000000000000",
    }
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["d_bad"],
        output=None,
        overwrite=True,
        decompress=True,
        skip_checksum=False,
    )
    await cmd.run(context)
    out = " ".join(capsys.readouterr().out.split())
    assert "Could not verify MD5 checksum" in out
    assert "Keeping downloaded" not in out
    assert "Failed to decompress asset" in out
    assert not (tmp_path / "corrupt_dir").exists()
    assert not list(tmp_path.glob(".*"))


@pytest.mark.anyio
async def test_decompress_checksum_mismatch_warns_and_extracts(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch, capsys
):
    monkeypatch.chdir(tmp_path)
    zip_buf = io.BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("hello.txt", "world")
    zip_bytes = zip_buf.getvalue()

    async def stream_zip():
        yield zip_bytes

    cmd = AssetCommand()
    rest_api = AsyncMock()
    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_zip()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "d_mis",
        "name": "mismatch_dir",
        "size": len(zip_bytes),
        "is_directory": True,
        "md5_checksum": "00000000000000000000000000000000",
    }
    context = _make_context(
        rest_api,
        parsed_args=Namespace(
            sub_command="download",
            resource_id=["d_mis"],
            output=None,
            overwrite=False,
            decompress=True,
            skip_checksum=False,
        ),
    )
    await cmd.run(context)
    out = " ".join(capsys.readouterr().out.split())
    assert "MD5 checksum mismatch" in out
    assert "Proceeding to decompress" in out
    assert (tmp_path / "mismatch_dir" / "hello.txt").read_bytes() == b"world"


@pytest.mark.anyio
async def test_download_sanitizes_traversal_resource_name(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    work_dir = tmp_path / "cwd"
    work_dir.mkdir()
    monkeypatch.chdir(work_dir)

    async def stream_file():
        yield b"safe"

    cmd = AssetCommand()
    rest_api = AsyncMock()
    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_file()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "r_trav",
        "name": "../../escaped.txt",
        "size": 4,
        "is_directory": False,
        "md5_checksum": None,
    }
    context = _make_context(
        rest_api,
        parsed_args=Namespace(
            sub_command="download",
            resource_id=["r_trav"],
            output=None,
            overwrite=False,
            decompress=False,
            skip_checksum=True,
        ),
    )
    await cmd.run(context)
    assert (work_dir / "escaped.txt").read_bytes() == b"safe"
    assert not (tmp_path / "escaped.txt").exists()


@pytest.mark.anyio
async def test_download_refuses_dangling_symlink_without_overwrite(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    link_path = tmp_path / "dangling.bin"
    try:
        link_path.symlink_to(tmp_path / "missing_target")
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this platform")

    async def stream_file():
        yield b"data"

    cmd = AssetCommand()
    rest_api = AsyncMock()
    rest_api.download_asset_by_resource_id = MagicMock(
        side_effect=lambda resource_id: stream_file()
    )
    rest_api.get_asset_by_resource_id.return_value = {
        "resource_id": "r_sym",
        "name": "dangling.bin",
        "size": 4,
        "is_directory": False,
        "md5_checksum": None,
    }
    context = _make_context(
        rest_api,
        parsed_args=Namespace(
            sub_command="download",
            resource_id=["r_sym"],
            output=str(link_path),
            overwrite=False,
            decompress=False,
            skip_checksum=True,
        ),
    )
    await cmd.run(context)
    rest_api.download_asset_by_resource_id.assert_not_called()
    assert link_path.is_symlink()

    context.parsed_args.overwrite = True
    await cmd.run(context)
    assert not link_path.is_symlink()
    assert link_path.read_bytes() == b"data"
