import asyncio

import pytest

from consortium.api.models.repository_models import AssetModel, PayloadModel
from consortium.api.models.stage_models import StageModel
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter
from tests.client_tests.completions import completions_for
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

pytestmark = pytest.mark.anyio

_DATETIME = "2026-01-01T00:00:00Z"
_STAGE_ID = "11111111-1111-4111-8111-111111111111"
_RESOURCE_ID = "22222222-2222-4222-8222-222222222222"
_LISTENER_ID_1 = "33333333-3333-4333-8333-333333333333"
_LISTENER_ID_2 = "44444444-4444-4444-8444-444444444444"


def _stage(**overrides):
    fields = {
        "stage_id": _STAGE_ID,
        "key": "win-x64",
        "name": "primary-stage",
        "description": "Stage description",
        "source_type": "PAYLOAD",
        "resource_id": _RESOURCE_ID,
        "allowed_listener_ids": [_LISTENER_ID_1],
        "max_downloads": 5,
        "download_count": 2,
        "enabled": True,
        "status": "ACTIVE",
        "datetime_created": _DATETIME,
        "datetime_last_served": _DATETIME,
        "stage_data": {"campaign": "red"},
    }
    fields.update(overrides)
    return wire_payload(StageModel, **fields)


@pytest.fixture
async def session(client_sessions, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return await connect_session(client_sessions)


def _interpreter(session) -> BaseConnectedInterpreter:
    return BaseConnectedInterpreter(
        prompt="> ",
        commands=[ExitCommand],
        client_session=session,
        repl_state=ReplState(),
    )


async def _type(session, *lines: str) -> None:
    with typed_input(*lines, "exit"):
        await asyncio.wait_for(_interpreter(session).run(), 10)


def _output(capsys) -> str:
    return " ".join(capsys.readouterr().out.split())


async def test_stage_sub_commands_and_ids_complete_from_the_server(
    session, fake_server
):
    fake_server.respond("GET", "/stages", body=[_stage()])
    fake_server.respond(
        "GET", "/payloads", body=[wire_payload(PayloadModel, resource_id=_RESOURCE_ID)]
    )
    fake_server.respond(
        "GET", "/assets", body=[wire_payload(AssetModel, resource_id=_LISTENER_ID_1)]
    )
    interpreter = _interpreter(session)

    assert await completions_for(interpreter, "stage ") == {
        "list",
        "info",
        "create",
        "upload",
        "update",
        "delete",
    }
    assert await completions_for(interpreter, "stage info ") == {_STAGE_ID}
    assert await completions_for(interpreter, "stage update ") == {_STAGE_ID}
    assert await completions_for(interpreter, "stage delete ") == {_STAGE_ID}
    assert await completions_for(interpreter, "stage create ") == {"payload", "asset"}
    assert await completions_for(interpreter, "stage create payload ") == {_RESOURCE_ID}
    assert await completions_for(interpreter, "stage create asset ") == {_LISTENER_ID_1}


async def test_stage_list_and_info_display_metadata(session, fake_server, capsys):
    served = _stage()
    nullable_stage = _stage(
        stage_id=_LISTENER_ID_2,
        key=None,
        name="open-stage",
        description="",
        allowed_listener_ids=None,
        max_downloads=None,
        download_count=0,
        enabled=False,
        status="DISABLED",
        datetime_last_served=None,
        stage_data={},
    )
    fake_server.respond("GET", "/stages", body=[served, nullable_stage])
    fake_server.respond("GET", f"/stages/{_STAGE_ID}", body=served)
    fake_server.respond("GET", f"/stages/{_LISTENER_ID_2}", body=nullable_stage)

    await _type(
        session,
        "stage list",
        f"stage info {_STAGE_ID}",
        f"stage info {_LISTENER_ID_2}",
    )

    output = _output(capsys)
    assert "primary-stage" in output
    assert "win-x64" in output
    assert "2/5" in output
    assert "2 / 5" in output
    assert _LISTENER_ID_1 in output
    assert "campaign" in output
    assert "open-stage" in output
    assert "DISABLED" in output
    assert "0 / unlimited" in output
    assert "Any" in output
    assert "Never" in output


async def test_stage_create_forwards_options_and_rejects_bad_stage_data(
    session, fake_server, capsys
):
    fake_server.respond("POST", "/stages", 201, _stage())

    await _type(
        session,
        f"stage create payload {_RESOURCE_ID} -k win-x64 -n primary-stage "
        f'-d "Stage description" -l {_LISTENER_ID_1} -l {_LISTENER_ID_2} '
        f'-m 5 --disabled --stage-data \'{{"campaign": "red"}}\'',
        f"stage create ASSET {_RESOURCE_ID}",
        f"stage create payload {_RESOURCE_ID} --stage-data not-json",
        f"stage create payload {_RESOURCE_ID} --stage-data '[1, 2]'",
    )

    output = _output(capsys)
    assert "Created stage 'primary-stage'" in output
    assert "Invalid JSON for --stage-data" in output
    assert "--stage-data must be a JSON object." in output

    sent = [body["json"] for body in fake_server.bodies("POST", "/stages")]
    assert sent == [
        {
            "source_type": "PAYLOAD",
            "resource_id": _RESOURCE_ID,
            "key": "win-x64",
            "name": "primary-stage",
            "description": "Stage description",
            "allowed_listener_ids": [_LISTENER_ID_1, _LISTENER_ID_2],
            "max_downloads": 5,
            "enabled": False,
            "stage_data": {"campaign": "red"},
        },
        {
            "source_type": "ASSET",
            "resource_id": _RESOURCE_ID,
            "key": None,
            "name": None,
            "description": "",
            "allowed_listener_ids": None,
            "max_downloads": None,
            "enabled": True,
            "stage_data": None,
        },
    ]


async def test_stage_upload_uploads_asset_and_registers_stage(
    session, fake_server, capsys, tmp_path
):
    fake_server.respond(
        "POST",
        "/assets",
        201,
        wire_payload(AssetModel, resource_id=_RESOURCE_ID, name="beacon.bin"),
    )
    fake_server.respond(
        "POST",
        "/stages",
        201,
        _stage(source_type="ASSET", resource_id=_RESOURCE_ID, name="beacon.bin"),
    )
    (tmp_path / "beacon.bin").write_bytes(b"stage-bytes")
    (tmp_path / "bundle_dir").mkdir()
    (tmp_path / "bundle_dir" / "run.sh").write_bytes(b"echo ok")

    await _type(
        session,
        "stage upload missing.bin",
        "stage upload beacon.bin --stage-data not-json",
        f'stage upload beacon.bin -k win-x64 -d "Staged drop" -l {_LISTENER_ID_1} '
        f'-m 1 --disabled --stage-data \'{{"tag": "v1"}}\'',
        "stage upload bundle_dir -n my-bundle",
    )

    output = _output(capsys)
    assert "Asset path not found" in output
    assert "Invalid JSON for --stage-data" in output
    assert "Uploaded asset file" in output
    assert "Uploaded asset directory" in output
    assert "Created stage 'beacon.bin'" in output

    asset_uploads = fake_server.bodies("POST", "/assets")
    assert [body["data"]["is_directory"] for body in asset_uploads] == ["false", "true"]
    assert [body["data"]["name"] for body in asset_uploads] == [
        "beacon.bin",
        "my-bundle",
    ]

    stage_creates = [body["json"] for body in fake_server.bodies("POST", "/stages")]
    assert stage_creates == [
        {
            "source_type": "ASSET",
            "resource_id": _RESOURCE_ID,
            "key": "win-x64",
            "name": "beacon.bin",
            "description": "Staged drop",
            "allowed_listener_ids": [_LISTENER_ID_1],
            "max_downloads": 1,
            "enabled": False,
            "stage_data": {"tag": "v1"},
        },
        {
            "source_type": "ASSET",
            "resource_id": _RESOURCE_ID,
            "key": None,
            "name": "my-bundle",
            "description": "",
            "allowed_listener_ids": None,
            "max_downloads": None,
            "enabled": True,
            "stage_data": None,
        },
    ]


@pytest.mark.parametrize(
    "options",
    [
        "-m 0",
        "-l not-a-uuid",
        "--stage-data '{\"ratio\": NaN}'",
        "--stage-data '{\"ratio\": 1e999}'",
    ],
)
async def test_stage_upload_rejects_invalid_options_before_uploading(
    session, fake_server, tmp_path, options
):
    fake_server.respond(
        "POST", "/assets", 201, wire_payload(AssetModel, resource_id=_RESOURCE_ID)
    )
    fake_server.respond("POST", "/stages", 201, _stage(source_type="ASSET"))
    (tmp_path / "drop.bin").write_bytes(b"data")

    await _type(session, f"stage upload drop.bin {options}")

    assert fake_server.calls("POST", "/assets") == 0
    assert fake_server.calls("POST", "/stages") == 0


async def test_stage_upload_names_the_current_directory(session, fake_server, tmp_path):
    fake_server.respond(
        "POST", "/assets", 201, wire_payload(AssetModel, resource_id=_RESOURCE_ID)
    )
    fake_server.respond("POST", "/stages", 201, _stage(source_type="ASSET"))

    await _type(session, "stage upload .")

    [asset_upload] = fake_server.bodies("POST", "/assets")
    [stage_create] = fake_server.bodies("POST", "/stages")
    assert asset_upload["data"]["name"] == tmp_path.name
    assert stage_create["json"]["name"] == tmp_path.name


async def test_stage_upload_reports_uploaded_asset_when_stage_creation_fails(
    session, fake_server, capsys, tmp_path
):
    fake_server.respond(
        "POST",
        "/assets",
        201,
        wire_payload(AssetModel, resource_id=_RESOURCE_ID, name="drop.bin"),
    )
    fake_server.fail(
        "POST",
        "/stages",
        409,
        "DUPLICATE_STAGE_KEY_ERROR",
        "Stage key already exists.",
    )
    (tmp_path / "drop.bin").write_bytes(b"data")

    await _type(session, "stage upload drop.bin -k dup-key")

    output = _output(capsys)
    assert _RESOURCE_ID in output
    assert "Stage key already exists." in output
    assert f"stage create asset {_RESOURCE_ID}" in output
    assert f"asset delete {_RESOURCE_ID}" in output


async def test_stage_update_and_delete_distinguish_unset_from_clear(
    session, fake_server, capsys
):
    fake_server.respond("PATCH", f"/stages/{_STAGE_ID}", 200, _stage())
    fake_server.respond("DELETE", f"/stages/{_STAGE_ID}", 204, None)
    command = _interpreter(session).commands["stage"]

    for conflicting in (
        ["update", _STAGE_ID, "-k", "a", "--clear-key"],
        ["update", _STAGE_ID, "-l", _LISTENER_ID_1, "--clear-allowed-listeners"],
        ["update", _STAGE_ID, "-m", "3", "--clear-max-downloads"],
        ["update", _STAGE_ID, "--enable", "--disable"],
    ):
        with pytest.raises(SystemExit):
            command.parse_arguments(conflicting)

    await _type(
        session,
        f"stage update {_STAGE_ID}",
        f"stage update {_STAGE_ID} --stage-data bad",
        f'stage update {_STAGE_ID} -n renamed -d "new desc" -k next-key '
        f"-l {_LISTENER_ID_1} -m 10 --disable --reset-download-count "
        f'--stage-data \'{{"k": "v"}}\'',
        f"stage update {_STAGE_ID} --clear-key --clear-allowed-listeners "
        f"--clear-max-downloads --enable",
        f"stage delete {_STAGE_ID}",
    )

    output = _output(capsys)
    assert "At least one field to update must be specified" in output
    assert "Invalid JSON for --stage-data" in output
    assert "Updated stage" in output
    assert f"Deleted stage '{_STAGE_ID}'" in output

    patches = [
        body["json"] for body in fake_server.bodies("PATCH", f"/stages/{_STAGE_ID}")
    ]
    assert patches == [
        {
            "name": "renamed",
            "description": "new desc",
            "key": "next-key",
            "allowed_listener_ids": [_LISTENER_ID_1],
            "max_downloads": 10,
            "enabled": False,
            "reset_download_count": True,
            "stage_data": {"k": "v"},
        },
        {
            "key": None,
            "allowed_listener_ids": None,
            "max_downloads": None,
            "enabled": True,
        },
    ]
    assert fake_server.calls("DELETE", f"/stages/{_STAGE_ID}") == 1
