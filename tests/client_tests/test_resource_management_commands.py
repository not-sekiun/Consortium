import asyncio
import hashlib
import zipfile

import pytest

from consortium.api.models.agent_models import AgentModel
from consortium.api.models.agent_template_models import AgentTemplateModel
from consortium.api.models.repository_models import (
    ArtifactModel,
    AssetModel,
    PayloadModel,
)
from consortium.client.commands.core_commands.exit import ExitCommand
from consortium.client.models.repl_state_model import ReplState
from consortium.client.repl_interface.base_interpreter import BaseConnectedInterpreter
from consortium.server.objects.repository_objects import RepositoryDirectory
from tests.archive_helpers import zip_bytes
from tests.client_tests.completions import completions_for
from tests.client_tests.conftest import connect_session, typed_input
from tests.client_tests.wire_payloads import wire_payload

_MODELS = {"asset": AssetModel, "artifact": ArtifactModel, "payload": PayloadModel}

pytestmark = pytest.mark.anyio

# The asset, artifact and payload commands, typed at a connected prompt against the
# in-memory server. Checks are on what the server received, the files written to the
# working directory, and what the user was told.

_DATETIME = "2026-01-01T00:00:00Z"
_KINDS = {
    "asset": "/assets",
    "artifact": "/artifacts",
    "payload": "/payloads",
}
# What the server holds in full. A resource only refers to it by the fields below.
_AGENT = {
    "agent_id": "agent-1",
    "agent_type": "TestAgent",
    "capabilities": {},
    "supported_capabilities": [],
    "name": "agent",
    "description": "",
    "endpoint": "10.0.0.1",
    "hostname": "full-agent-host",
    "user": "root",
    "is_admin": True,
    "os": "linux",
    "version": "1",
    "arch": "x64",
    "pid": 123,
    "locale": "en_US",
    "remote_ip": "10.0.0.1",
    "local_ip": "127.0.0.1",
    "datetime_first_checked_in": _DATETIME,
    "datetime_last_checked_in": _DATETIME,
    "status": "ACTIVE",
    "connected_listener": None,
    "agent_data": {},
}
_TEMPLATE = {
    "agent_template_id": "6b5a4938-2716-4504-93f2-e1d0c9b8a7f6",
    "agent_type": "TestAgent",
    "label": "template-label",
    "name": "template-name",
    "description": "full-template-description",
    "authors": [],
    "version": "1",
    "compatible_framework_version": "1",
    "compatible_listener_types": [],
    "options": {},
}
_AGENT_REFERENCE = {key: _AGENT[key] for key in ("agent_id", "name", "agent_type")}
_TEMPLATE_REFERENCE = {
    key: _TEMPLATE[key] for key in ("agent_template_id", "label", "name")
}
# Where the verbose view of each kind gets the full object, and text only that has.
_ORIGINS = {
    "artifact": ("/agents/agent-1", AgentModel, _AGENT, "full-agent-host"),
    "payload": (
        "/agent-templates/6b5a4938-2716-4504-93f2-e1d0c9b8a7f6",
        AgentTemplateModel,
        _TEMPLATE,
        "full-template-description",
    ),
}
# Each kind's ownership data, with the owner still present or since deleted.
_DATA = {
    "asset": [
        {
            "user_account": {
                "user_account_id": "0e9d8c7b-6a59-4483-b726-15f4e3d2c1b0",
                "username": "admin",
                "role": "admin",
            },
            "resolved_user_account": {
                "user_account_id": "0e9d8c7b-6a59-4483-b726-15f4e3d2c1b0"
            },
        },
        {
            "user_account": {
                "user_account_id": "0e9d8c7b-6a59-4483-b726-15f4e3d2c1b0",
                "username": "gone",
                "role": "operator",
            },
            "resolved_user_account": None,
        },
    ],
    "artifact": [
        {
            "agent": {
                "name": "agent",
                "agent_id": "agent-1",
                "agent_type": "TestAgent",
            },
            "resolved_agent": _AGENT_REFERENCE,
        },
        {"agent": None, "resolved_agent": None},
    ],
    "payload": [
        {
            "build_parameters": {"sleep": 5},
            "agent_template": {"label": "template-label", "name": "template-name"},
            "agent_type": "TestAgent",
            "resolved_agent_template": _TEMPLATE_REFERENCE,
        },
        {
            "build_parameters": {},
            "agent_template": {"label": "template-label", "name": "template-name"},
            "agent_type": "TestAgent",
            "resolved_agent_template": None,
        },
    ],
}


def _resource(name="sample.bin", data=None, md5=None, is_directory=False, size=13):
    return {
        "resource_id": "4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10",
        "name": name,
        "description": "desc",
        "size": size,
        "exists_on_disk": True,
        "md5_checksum": md5,
        "datetime_created": _DATETIME,
        "datetime_modified": _DATETIME,
        "is_directory": is_directory,
        "data": data if data is not None else {},
    }


@pytest.fixture
async def session(client_sessions, tmp_path, monkeypatch):
    # Downloads default to the working directory; relative paths keep typed lines free
    # of platform path separators.
    monkeypatch.chdir(tmp_path)
    return await connect_session(client_sessions)


def _interpreter(session) -> BaseConnectedInterpreter:
    # Every connected interpreter carries the resource management commands.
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
    # Rich wraps long lines; join them so messages can be matched as one string.
    return " ".join(capsys.readouterr().out.split())


def _serve_origin(fake_server, kind: str) -> None:
    path, model, origin, _ = _ORIGINS[kind]
    fake_server.respond("GET", path, body=wire_payload(model, **origin))


def _serve_download(fake_server, kind: str, resource: dict, content: bytes) -> None:
    async def chunks():
        yield content

    fake_server.respond(
        "GET",
        f"{_KINDS[kind]}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10",
        body=wire_payload(_MODELS[kind], **resource),
    )
    fake_server.respond(
        "GET",
        f"{_KINDS[kind]}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10/download",
        200,
        chunks,
    )


def _downloads(fake_server, kind: str) -> int:
    return fake_server.calls(
        "GET", f"{_KINDS[kind]}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10/download"
    )


@pytest.mark.parametrize(
    ("kind", "extra_sub_commands", "info_takes_verbose"),
    [("asset", {"upload"}, False), ("artifact", set(), True), ("payload", set(), True)],
)
async def test_sub_commands_complete_and_info_ids_come_from_the_server(
    session, fake_server, kind, extra_sub_commands, info_takes_verbose
):
    resource_id = "8e7d6c5b-4a39-4281-9706-f5e4d3c2b103"
    fake_server.respond(
        "GET",
        f"{_KINDS[kind]}",
        body=[wire_payload(_MODELS[kind], resource_id=resource_id)],
    )
    interpreter = _interpreter(session)
    command = interpreter.commands[kind]

    assert await completions_for(interpreter, f"{kind} ") == {
        "list",
        "info",
        "download",
        "rename",
        "describe",
        "delete",
        *extra_sub_commands,
    }
    assert await completions_for(interpreter, f"{kind} info ") == {resource_id}
    assert command.parse_arguments(
        ["download", "4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10", "--skip-checksum"]
    ).skip_checksum
    if info_takes_verbose:
        assert command.parse_arguments(
            ["info", "4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10", "--verbose"]
        ).verbose
    else:
        with pytest.raises(SystemExit):
            command.parse_arguments(
                ["info", "4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10", "--verbose"]
            )


@pytest.mark.parametrize("kind", list(_KINDS))
@pytest.mark.parametrize("owner_present", [True, False])
async def test_list_info_and_edits_reach_the_server(
    session, fake_server, capsys, kind, owner_present
):
    route = _KINDS[kind]
    resource = _resource(name=f"my-{kind}", data=_DATA[kind][0 if owner_present else 1])
    served = wire_payload(_MODELS[kind], **resource)
    fake_server.respond("GET", f"{route}", body=[served])
    for method in ("GET", "PATCH"):
        fake_server.respond(
            method, f"{route}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10", body=served
        )
    info_lines = [f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10"]
    if kind != "asset":
        _serve_origin(fake_server, kind)
        info_lines.append(f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -v")

    await _type(
        session,
        f"{kind} list",
        *info_lines,
        f"{kind} rename 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 renamed",
        f"{kind} describe 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 described",
        f"{kind} delete 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10",
    )

    output = _output(capsys)
    assert f"my-{kind}" in output
    # Nothing failed: no error line, and every edit reported its success.
    assert "Error" not in output
    assert "[-]" not in output
    for confirmation in ("Renamed", "Updated description", "Deleted"):
        assert confirmation in output
    assert [
        body["json"]
        for body in fake_server.bodies(
            "PATCH", f"{route}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10"
        )
    ] == [
        {"name": "renamed"},
        {"description": "described"},
    ]
    assert (
        fake_server.calls("DELETE", f"{route}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10")
        == 1
    )


@pytest.mark.parametrize("kind", list(_ORIGINS))
async def test_only_a_verbose_view_of_a_resolved_resource_fetches_its_origin(
    session, fake_server, capsys, kind
):
    path, _, _, full_only = _ORIGINS[kind]
    route = f"{_KINDS[kind]}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10"
    resolved, unresolved = (
        wire_payload(_MODELS[kind], **_resource(data=data)) for data in _DATA[kind]
    )
    fake_server.respond("GET", route, body=resolved)
    _serve_origin(fake_server, kind)

    await _type(session, f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10")
    assert fake_server.calls("GET", path) == 0
    assert full_only not in _output(capsys)

    await _type(session, f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -v")
    assert fake_server.calls("GET", path) == 1
    assert full_only in _output(capsys)

    fake_server.respond("GET", route, body=unresolved)
    await _type(session, f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -v")
    assert fake_server.calls("GET", path) == 1
    assert "no longer exists" in _output(capsys)


# Refused for want of the read permission, or deleted since the resource was read.
@pytest.mark.parametrize(
    ("status", "code"), [(403, "FORBIDDEN_ERROR"), (404, "NOT_FOUND_ERROR")]
)
@pytest.mark.parametrize(
    ("kind", "still_shown"),
    [
        ("artifact", ["my-resource", "agent-1"]),
        ("payload", ["my-resource", "template-label", "template-name"]),
    ],
)
async def test_a_verbose_view_shows_the_resource_when_its_origin_cannot_be_read(
    session, fake_server, capsys, kind, still_shown, status, code
):
    path = _ORIGINS[kind][0]
    fake_server.respond(
        "GET",
        f"{_KINDS[kind]}/4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10",
        body=wire_payload(
            _MODELS[kind], **_resource(name="my-resource", data=_DATA[kind][0])
        ),
    )
    fake_server.fail("GET", path, status, code, "Refused")

    await _type(session, f"{kind} info 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -v")

    output = _output(capsys)
    for text in still_shown:
        assert text in output
    assert code in output


async def test_the_payload_list_shows_the_agent_type_without_its_template(
    session, fake_server, capsys
):
    data = _DATA["payload"][1] | {"agent_type": "GoneType"}
    fake_server.respond(
        "GET",
        "/payloads",
        body=[wire_payload(PayloadModel, **_resource(data=data))],
    )

    await _type(session, "payload list")

    assert "GoneType" in _output(capsys)


async def test_a_file_download_respects_existing_paths_and_overwrite(
    session, fake_server, tmp_path
):
    _serve_download(fake_server, "asset", _resource(), b"payload-bytes")
    target = tmp_path / "sample.bin"

    await _type(
        session, "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 --skip-checksum"
    )
    assert target.read_bytes() == b"payload-bytes"

    # An existing file is kept unless --overwrite is given.
    target.write_bytes(b"existing")
    await _type(
        session, "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 --skip-checksum"
    )
    assert target.read_bytes() == b"existing"
    assert _downloads(fake_server, "asset") == 1

    await _type(
        session,
        "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 --skip-checksum -w",
    )
    assert target.read_bytes() == b"payload-bytes"

    # A directory in the way is never replaced, even with --overwrite.
    (tmp_path / "in_the_way").mkdir()
    await _type(
        session,
        "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 --skip-checksum -w -o in_the_way",
    )
    assert _downloads(fake_server, "asset") == 2
    assert (tmp_path / "in_the_way").is_dir()


async def test_asset_upload_sends_files_and_directories(session, fake_server, tmp_path):
    fake_server.respond(
        "POST",
        "/assets",
        201,
        wire_payload(AssetModel, name="uploaded"),
    )
    (tmp_path / "upload.txt").write_bytes(b"abc")
    (tmp_path / "upload_dir").mkdir()
    (tmp_path / "upload_dir" / "inner.txt").write_bytes(b"xyz")

    await _type(
        session,
        "asset upload missing.txt",
        "asset upload upload.txt",
        "asset upload upload_dir",
        "asset upload .",
        "asset upload upload_dir/..",
    )

    # A missing path is refused locally; the others are sent with their kind and name.
    sent = fake_server.bodies("POST", "/assets")
    assert [(body["data"]["is_directory"], body["data"]["name"]) for body in sent] == [
        ("false", "upload.txt"),
        ("true", "upload_dir"),
        ("true", tmp_path.name),
        ("true", tmp_path.name),
    ]


@pytest.mark.parametrize(
    ("server_md5", "skip", "warned", "digests_shown"),
    [
        ("match", False, False, ["match"]),
        ("0" * 32, False, True, ["0" * 32, "match"]),
        ("0" * 32, True, False, []),
        (None, False, True, []),
    ],
)
async def test_file_downloads_report_their_checksum_and_keep_the_file(
    session, fake_server, capsys, tmp_path, server_md5, skip, warned, digests_shown
):
    actual_md5 = hashlib.md5(b"hello").hexdigest()
    md5 = actual_md5 if server_md5 == "match" else server_md5
    _serve_download(fake_server, "asset", _resource(name="file.txt", md5=md5), b"hello")
    capsys.readouterr()

    await _type(
        session,
        "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10"
        + (" --skip-checksum" if skip else ""),
    )

    output = _output(capsys)
    # A mismatch or a missing checksum warns, but the download is always kept.
    assert (tmp_path / "file.txt").read_bytes() == b"hello"
    assert ("[!]" in output) is warned
    for digest in digests_shown:
        assert (actual_md5 if digest == "match" else digest) in output
    if skip:
        assert actual_md5 not in output


@pytest.mark.parametrize("kind", list(_KINDS))
async def test_directory_downloads_verify_and_optionally_decompress(
    session, fake_server, capsys, tmp_path, kind
):
    source = tmp_path / "source"
    source.mkdir()
    (source / "nested.txt").write_bytes(b"ok")
    directory_md5 = RepositoryDirectory(source).compute_md5_checksum()
    _serve_download(
        fake_server,
        kind,
        _resource(name="bundle", md5=directory_md5, is_directory=True),
        zip_bytes({"nested.txt": b"ok"}),
    )

    await _type(session, f"{kind} download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10")
    assert zipfile.is_zipfile(tmp_path / "bundle.zip")
    assert directory_md5 in _output(capsys)
    (tmp_path / "bundle.zip").unlink()

    await _type(session, f"{kind} download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -d")
    assert (tmp_path / "bundle" / "nested.txt").read_bytes() == b"ok"
    assert directory_md5 in _output(capsys)
    # Neither the archive nor a temporary download is left beside the directory.
    assert sorted(path.name for path in tmp_path.iterdir()) == ["bundle", "source"]

    # An extracted directory already there is not replaced, even with --overwrite.
    await _type(session, f"{kind} download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -d -w")
    assert _downloads(fake_server, kind) == 2


async def test_a_checksum_mismatch_still_decompresses_with_a_warning(
    session, fake_server, capsys, tmp_path
):
    _serve_download(
        fake_server,
        "asset",
        _resource(name="mismatch_dir", md5="0" * 32, is_directory=True),
        zip_bytes({"hello.txt": b"world"}),
    )

    await _type(session, "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -d")

    assert "[!]" in _output(capsys)
    assert (tmp_path / "mismatch_dir" / "hello.txt").read_bytes() == b"world"


@pytest.mark.parametrize(
    "archive",
    [b"not a zip archive", zip_bytes({"../evil.txt": b"evil"})],
    ids=["corrupt", "zip-slip"],
)
async def test_an_archive_that_cannot_be_extracted_leaves_nothing_behind(
    session, fake_server, capsys, tmp_path, archive
):
    _serve_download(
        fake_server,
        "asset",
        _resource(name="bad_dir", md5="0" * 32, is_directory=True),
        archive,
    )

    await _type(session, "asset download 4f3e2d1c-0b9a-4877-8665-5d4c3b2a1f10 -d")

    assert "[-]" in _output(capsys)
    assert list(tmp_path.iterdir()) == []
    assert not (tmp_path.parent / "evil.txt").exists()
