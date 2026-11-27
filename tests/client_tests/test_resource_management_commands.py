from __future__ import annotations

import pathlib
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
async def test_resource_download_and_asset_upload(tmp_path: pathlib.Path):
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
    }

    target_file = tmp_path / "sample.bin"
    context.parsed_args = Namespace(
        sub_command="download",
        resource_id=["a1"],
        output=str(target_file),
        overwrite=False,
        decompress=False,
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
