import asyncio
import hashlib
import json
import os
import pathlib
import re
import stat
import subprocess
import sys
import tempfile
import uuid
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from consortium.cli import output
from consortium.cli.commands import repo
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.operations import repositories
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.framework.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.services.repository_service import RepositoryService
from tests.cli_tests.conftest import write_server_config

FILE_ID = "abcdef00-0000-4000-8000-000000000001"
MISSING_ID = "abcdef00-0000-4000-8000-000000000002"
DIRECTORY_ID = "12345600-0000-4000-8000-000000000003"


@pytest.fixture
def environment(tmp_path, monkeypatch):
    data = tmp_path / "server-data"
    data.mkdir(parents=True, exist_ok=True)
    database_file = tmp_path / "consortium.db"
    write_server_config(data / "server_config.yaml", database_file)
    contexts = []

    def make_context(**kwargs):
        context = CLIContext(server_data_directory=data, **kwargs)
        context.get_server_services = Mock(wraps=context.get_server_services)
        contexts.append(context)
        return context

    monkeypatch.setattr(repo, "CLIContext", make_context)
    return SimpleNamespace(
        data=data,
        database_file=database_file,
        contexts=contexts,
        make_context=make_context,
    )


@pytest.fixture
def seeded(environment):
    async def _seed() -> pathlib.Path:
        async with environment.make_context() as context:
            services = await context.open_database()
            service = services.assets_repository_service
            root = service.repository_directory_path
            root.mkdir(parents=True, exist_ok=True)
            for identifier, name in (
                (FILE_ID, "report.txt"),
                (MISSING_ID, "missing.txt"),
            ):
                with patch.object(uuid, "uuid4", return_value=uuid.UUID(identifier)):
                    await service.create_file(
                        content=b"hello",
                        name=name,
                        description="Description",
                        data={"user_account": None, "domain": "example"},
                    )
            with patch.object(uuid, "uuid4", return_value=uuid.UUID(DIRECTORY_ID)):
                directory = await service.create_directory(name="folder")
            (directory.path / "inside.txt").write_text("inside")
            (root / MISSING_ID).unlink()
            (root / "loose.txt").write_text("loose")
            (root / "loose-dir").mkdir()
            (root / "loose-dir" / "nested.txt").write_text("nested")
            (root / ".gitkeep").touch()
            return root

    return asyncio.run(_seed())


def invoke(capsys, arguments, expected=0):
    assert run(argv=["repo", *arguments, "--json"]) == expected
    captured = capsys.readouterr()
    envelope = json.loads(captured.out)
    assert set(envelope) == {"ok", "result", "errors"}
    assert envelope["ok"] is (expected == 0)
    assert bool(envelope["errors"]) is (expected != 0)
    assert captured.err == ""
    return envelope["result"]


def metadata(environment, repository: str = "assets"):
    async def _read():
        async with environment.make_context() as context:
            services = await context.open_database()
            service = getattr(services, f"{repository}_repository_service")
            records = await service._repository_database.get_all_resources(
                service.repository_name
            )
            return {str(record.resource_id): record for record in records}

    return asyncio.run(_read())


def test_repo_help(environment, capsys):
    with pytest.raises(SystemExit) as error:
        run(argv=["repo", "--help"])
    assert error.value.code == 0
    help_text = capsys.readouterr().out
    assert "{list,browse,show,open,export,delete,clear}" in help_text
    assert "browse" in help_text
    assert "--server-config" in help_text
    assert "until restart" in help_text
    assert environment.contexts == []


def test_uninitialized_summary_is_read_only(environment, capsys):
    result = invoke(capsys=capsys, arguments=["list"])
    assert [item["repository"] for item in result] == [
        "assets",
        "artifacts",
        "payloads",
    ]
    assert all(
        item["tracked_count"]
        == item["missing_count"]
        == item["untracked_count"]
        == item["total_size"]
        == 0
        for item in result
    )
    assert not list(environment.data.rglob(".repository.json"))
    assert metadata(environment=environment) == {}


def test_existing_uninitialized_directory_is_read_only(environment, capsys):
    root = environment.data / "assets"
    root.mkdir(parents=True)
    (root / ".gitkeep").touch()
    (root / "loose.txt").write_text("loose")
    entries = invoke(capsys=capsys, arguments=["list", "assets"])
    assert len(entries) == 1 and entries[0]["status"] == "untracked"
    assert not (root / ".repository.json").exists()
    assert metadata(environment=environment) == {}


def test_list_summary_filters_and_no_checksums(
    seeded, environment, capsys, monkeypatch
):
    before = metadata(environment=environment)
    forbidden = Mock(side_effect=AssertionError("list computed checksum"))
    monkeypatch.setattr(RepositoryFile, "compute_md5_checksum", forbidden)
    monkeypatch.setattr(RepositoryDirectory, "compute_md5_checksum", forbidden)
    result = invoke(capsys=capsys, arguments=["list"])
    assert result[0] == {
        "repository": "assets",
        "tracked_count": 2,
        "missing_count": 1,
        "untracked_count": 2,
        "total_size": 22,
    }
    for status, count in (("tracked", 2), ("missing", 1), ("untracked", 2)):
        entries = invoke(
            capsys=capsys, arguments=["list", "assets", "--status", status]
        )
        assert len(entries) == count
        assert all(
            item["status"] == status and item["md5_checksum"] is None
            for item in entries
        )
        assert [item["name"].lower() for item in entries] == sorted(
            item["name"].lower() for item in entries
        )
    assert metadata(environment=environment) == before
    assert MISSING_ID in metadata(environment=environment)


def test_database_error_is_reported_as_operation_error(
    environment, capsys, monkeypatch
):
    async def fail_load(self):
        raise RepositoryDatabaseError(
            operation="read the assets repository metadata",
            underlying_error="database read failed",
        )

    monkeypatch.setattr(RepositoryService, "load_repository_metadata", fail_load)
    invoke(capsys=capsys, arguments=["list", "assets"], expected=1)


def test_missing_database_config_is_an_error(environment, capsys):
    write_server_config(environment.data / "server_config.yaml", None)
    invoke(capsys=capsys, arguments=["list", "assets"], expected=1)


@pytest.mark.parametrize("placement", ["group", "subcommand"])
def test_explicit_server_config_option(environment, tmp_path, capsys, placement):
    custom_db = tmp_path / "custom.db"
    custom_config = tmp_path / "custom_server_config.yaml"
    write_server_config(custom_config, custom_db)
    write_server_config(environment.data / "server_config.yaml", None)

    arguments = (
        ["--server-config", str(custom_config), "list"]
        if placement == "group"
        else ["list", "--server-config", str(custom_config)]
    )
    result = invoke(capsys=capsys, arguments=arguments)
    assert [item["repository"] for item in result] == [
        "assets",
        "artifacts",
        "payloads",
    ]
    assert custom_db.exists()


def test_show_tracked_missing_untracked_and_prefix(seeded, capsys):
    entry = invoke(capsys=capsys, arguments=["show", "assets", FILE_ID.upper()])
    assert entry["md5_checksum"] == hashlib.md5(b"hello").hexdigest()
    assert entry["data"] == {"user_account": None, "domain": "example"}
    assert entry["description"] == "Description"
    assert entry["datetime_created"] and entry["datetime_modified"]
    assert entry["size"] == 5
    missing = invoke(capsys=capsys, arguments=["show", "assets", MISSING_ID])
    assert missing["status"] == "missing"
    assert (
        missing["size"]
        is missing["md5_checksum"]
        is missing["datetime_modified"]
        is None
    )
    untracked = invoke(
        capsys=capsys,
        arguments=["show", "assets", "--untracked", "loose-dir/nested.txt"],
    )
    assert untracked["name"] == "nested.txt"
    assert untracked["relative_path"] == "loose-dir/nested.txt"
    assert untracked["resource_id"] is None
    assert untracked["md5_checksum"] == hashlib.md5(b"nested").hexdigest()
    prefix = invoke(capsys=capsys, arguments=["show", "assets", " 123456 "])
    assert prefix["resource_id"] == DIRECTORY_ID
    assert prefix["is_directory"] and prefix["md5_checksum"]
    assert run(argv=["repo", "show", "assets", "abcdef", "--json"]) == 2
    message = json.loads(capsys.readouterr().out)["errors"][0]["message"]
    assert FILE_ID in message and MISSING_ID in message


@pytest.mark.parametrize(
    "path",
    [
        "",
        " ",
        ".",
        "..",
        "../outside",
        "/absolute",
        "C:relative",
        "C:\\absolute",
        "\\absolute",
        "nul\x00byte",
        ".gitkeep",
        ".GITKEEP",
        ".gitkeep.",
        "loose.txt:stream",
        FILE_ID,
        FILE_ID + "/child",
        "absent",
    ],
)
def test_invalid_untracked_paths(seeded, capsys, path):
    invoke(capsys=capsys, arguments=["show", "assets", "--untracked", path], expected=2)


@pytest.mark.parametrize(
    "arguments",
    [
        ["list", "--status", "tracked"],
        ["show", "assets"],
        ["show", "assets", FILE_ID, "--untracked", "loose.txt"],
        ["show", "assets", "not-an-id"],
        ["show", "assets", " "],
        ["open", "assets"],
        ["open", "assets", FILE_ID, "--untracked", "loose.txt"],
        ["export", "assets", FILE_ID],
        ["delete", "assets", "--yes"],
        ["delete", "assets", FILE_ID, "--untracked", "loose.txt", "--yes"],
        ["list", "invalid"],
        ["list", "assets", "--status", "invalid"],
    ],
)
def test_usage_errors_are_json(seeded, capsys, arguments):
    invoke(capsys=capsys, arguments=arguments, expected=2)


@pytest.mark.parametrize(
    "selector, is_directory, expected_name",
    [
        ([FILE_ID], False, "report.txt"),
        ([DIRECTORY_ID], True, "folder"),
        (["--untracked", "loose.txt"], False, "loose.txt"),
        (["--untracked", "loose-dir"], True, "loose-dir"),
    ],
)
def test_export_files_and_directories(
    seeded, tmp_path, capsys, selector, is_directory, expected_name
):
    destination = tmp_path / "exports"
    result = invoke(
        capsys=capsys,
        arguments=["export", "assets", *selector, "--to", str(destination)],
    )
    path = destination / expected_name
    assert result["destination"] == str(path)
    assert result["is_directory"] is is_directory
    assert path.is_dir() is is_directory
    assert result["size"] > 0
    assert (
        (path / ("inside.txt" if expected_name == "folder" else "nested.txt")).exists()
        if is_directory
        else path.read_bytes() in (b"hello", b"loose")
    )


@pytest.mark.parametrize(
    "name, expected",
    [
        ('<re>po:rt"|?*.txt', "report.txt"),
        ("../../dir/sub/report.txt", "report.txt"),
        ("foo\\bar\\report.txt", "report.txt"),
        ("foo/bar/", FILE_ID),
        ("v1..2.txt", "v1..2.txt"),
        ("NUL", FILE_ID),
        ("con.txt", FILE_ID),
        ("PRN", FILE_ID),
        ("AUX", FILE_ID),
        ("COM1", FILE_ID),
        ("LPT1.log", FILE_ID),
        ("...", FILE_ID),
        ("  .", FILE_ID),
        ("", FILE_ID),
        ("trailing.txt. ", "trailing.txt"),
        # Shown as `annualexe.pdf` where the text after the character is reversed.
        ("annual\u202efdp.exe", "annualu202efdp.exe"),
        ("a\x9b2J\x7f\n.txt", "ax9b2Jx7f.txt"),
    ],
)
def test_safe_export_name(seeded, environment, tmp_path, capsys, name, expected):
    async def _rename():
        async with environment.make_context() as context:
            services = await context.open_database()
            service = services.assets_repository_service
            await service.load_repository_metadata()
            await service.update_resource_by_resource_id(resource_id=FILE_ID, name=name)

    asyncio.run(_rename())
    result = invoke(
        capsys=capsys,
        arguments=["export", "assets", FILE_ID, "--to", str(tmp_path / "exports")],
    )
    assert pathlib.Path(result["destination"]).name == expected


# An operator can set a name over the REST API, and an agent can name a file it uploads.
@pytest.mark.parametrize("arguments", [["list", "assets"], ["show", "assets", FILE_ID]])
@pytest.mark.parametrize("width", [None, 60, 120])
def test_a_name_cannot_control_the_terminal_or_forge_a_line(
    seeded, environment, capsys, monkeypatch, arguments, width
):
    hostile = "a\x1b]52;c;YQ==\x1b\\\x1b[2J\x9b2J\u202e\n[+] Deleted 4 entries"

    async def _rename():
        async with environment.make_context() as context:
            services = await context.open_database()
            service = services.assets_repository_service
            await service.load_repository_metadata()
            await service.update_resource_by_resource_id(
                resource_id=FILE_ID, name=hostile, description=hostile
            )

    asyncio.run(_rename())
    if width is not None:
        monkeypatch.setenv("TERM", "xterm-256color")
        console = type(output.stdout_console)(
            force_terminal=True, legacy_windows=False, width=width
        )
        monkeypatch.setattr(output, "stdout_console", console)

    assert run(argv=["repo", *arguments]) == output.EXIT_OK
    colors = re.compile(r"\x1b\[[0-9;]*m")
    shown = colors.sub("", capsys.readouterr().out)

    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202e]", shown)
    assert r"\x1b[2J" in shown
    assert "[+] Deleted 4 entries" in shown
    assert not any(line.startswith("[+]") for line in shown.splitlines())
    if width is not None:
        assert all(len(line) <= width for line in shown.splitlines())


@pytest.mark.parametrize(
    "identifier, name", [(FILE_ID, "report.txt"), (DIRECTORY_ID, "folder")]
)
def test_export_collision_and_clean_overwrite(
    seeded, tmp_path, capsys, identifier, name
):
    exports = tmp_path / "exports"
    exports.mkdir()
    destination = exports / name
    destination.mkdir()
    (destination / "stale").touch()
    arguments = ["export", "assets", identifier, "--to", str(exports)]
    invoke(capsys=capsys, arguments=arguments, expected=1)
    assert (destination / "stale").exists()
    invoke(capsys=capsys, arguments=arguments + ["--overwrite"])
    assert not (destination / "stale").exists()
    assert destination.is_dir() is (identifier == DIRECTORY_ID)


def test_export_missing_and_repository_destination(seeded, tmp_path, capsys):
    invoke(
        capsys=capsys,
        arguments=["export", "assets", MISSING_ID, "--to", str(tmp_path / "exports")],
        expected=1,
    )
    for directory in (seeded, seeded / "subdir"):
        invoke(
            capsys=capsys,
            arguments=["export", "assets", FILE_ID, "--to", str(directory)],
            expected=2,
        )
    assert not (seeded / "subdir").exists()


@pytest.mark.parametrize("selectors", [[], [FILE_ID, "--untracked", "loose.txt"]])
def test_export_requires_exactly_one_selector(seeded, tmp_path, capsys, selectors):
    invoke(
        capsys=capsys,
        arguments=["export", "assets", *selectors, "--to", str(tmp_path / "exports")],
        expected=2,
    )
    assert not (tmp_path / "exports").exists()


def test_export_concurrent_disappearance(
    seeded, environment, tmp_path, capsys, monkeypatch
):
    monkeypatch.setattr(
        repositories.shutil, "copy2", Mock(side_effect=FileNotFoundError("disappeared"))
    )
    invoke(
        capsys=capsys,
        arguments=["export", "assets", FILE_ID, "--to", str(tmp_path / "exports")],
        expected=1,
    )


def test_open_exports_copy_and_calls_viewer(seeded, tmp_path, capsys, monkeypatch):
    directory = tmp_path / "open-copy"
    directory.mkdir()
    make_temp = Mock(return_value=str(directory))
    viewer = Mock()
    monkeypatch.setattr(repositories.tempfile, "mkdtemp", make_temp)
    monkeypatch.setattr(repositories, "open_path_in_viewer", viewer)
    result = invoke(capsys=capsys, arguments=["open", "assets", FILE_ID])
    make_temp.assert_called_once_with(prefix="consortium_repo_open_")
    viewer.assert_called_once_with(path=directory / "report.txt")
    assert result["exported_path"] == str(directory / "report.txt")
    assert (directory / "report.txt").read_bytes() == b"hello"
    assert (seeded / FILE_ID).exists()


@pytest.mark.parametrize("platform", ["win32", "darwin", "linux"])
def test_viewer_dispatch_and_failure(tmp_path, monkeypatch, platform):
    monkeypatch.setattr(sys, "platform", platform)
    opener = Mock()
    monkeypatch.setattr(os, "startfile", opener, raising=False)
    process = Mock()
    monkeypatch.setattr(subprocess, "run", process)
    repositories.open_path_in_viewer(path=tmp_path)
    if platform == "win32":
        opener.assert_called_once_with(tmp_path)
        opener.side_effect = OSError("viewer failed")
    else:
        process.assert_called_once_with(
            args=["open" if platform == "darwin" else "xdg-open", str(tmp_path)],
            check=True,
            capture_output=True,
        )
        process.side_effect = subprocess.CalledProcessError(returncode=1, cmd="viewer")
    with pytest.raises(CLIOperationError, match="viewer failed|Cannot open"):
        repositories.open_path_in_viewer(path=tmp_path)


def test_delete_tracked_and_missing_preserves_unrelated_records(
    seeded, environment, capsys
):
    result = invoke(
        capsys=capsys, arguments=["delete", "assets", FILE_ID, FILE_ID.upper(), "--yes"]
    )
    assert len(result["successes"]) == 1
    assert not (seeded / FILE_ID).exists()
    assert MISSING_ID in metadata(environment=environment)
    invoke(capsys=capsys, arguments=["delete", "assets", MISSING_ID, "--yes"])
    assert set(metadata(environment=environment)) == {DIRECTORY_ID}


def test_delete_untracked_dry_run_and_multiple_paths(seeded, environment, capsys):
    arguments = [
        "delete",
        "assets",
        "--untracked",
        "loose.txt",
        "--untracked",
        "loose-dir",
        "--untracked",
        "loose.txt",
    ]
    before = metadata(environment=environment)
    result = invoke(capsys=capsys, arguments=[*arguments, "--dry-run"])
    assert len(result["successes"]) == 2
    assert not any(item["changed"] for item in result["successes"])
    assert (seeded / "loose.txt").exists()
    invoke(capsys=capsys, arguments=[*arguments, "--yes"])
    assert not (seeded / "loose.txt").exists() and not (seeded / "loose-dir").exists()
    assert metadata(environment=environment) == before


def test_delete_tracked_dry_run(seeded, environment, capsys):
    before = metadata(environment=environment)
    result = invoke(
        capsys=capsys, arguments=["delete", "assets", FILE_ID, MISSING_ID, "--dry-run"]
    )
    assert len(result["successes"]) == 2
    assert (seeded / FILE_ID).exists()
    assert metadata(environment=environment) == before


@pytest.mark.parametrize("clear", [False, True])
def test_untracked_partial_failure(seeded, capsys, monkeypatch, clear):
    remove = repositories._remove_path

    def fail_one(path):
        if path.name == "loose.txt":
            raise PermissionError("cannot delete")
        remove(path=path)

    monkeypatch.setattr(repositories, "_remove_path", fail_one)
    arguments = (
        ["clear", "assets", "--include-untracked", "--yes"]
        if clear
        else [
            "delete",
            "assets",
            "--untracked",
            "loose.txt",
            "--untracked",
            "loose-dir",
            "--yes",
        ]
    )
    result = invoke(capsys=capsys, arguments=arguments, expected=1)
    assert result["failures"] == [{"identifier": "loose.txt", "error": "cannot delete"}]
    assert (seeded / "loose.txt").exists()
    assert not (seeded / "loose-dir").exists()
    assert (seeded / ".gitkeep").exists()


@pytest.mark.parametrize(
    "command", [["delete", "assets", FILE_ID], ["clear", "assets"]]
)
def test_confirmation_guards_cancel_and_accept(seeded, capsys, monkeypatch, command):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    invoke(capsys=capsys, arguments=command, expected=2)
    assert (seeded / FILE_ID).exists()
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    from consortium.cli.ui import widgets

    confirm = Mock(return_value=False)
    monkeypatch.setattr(widgets, "confirm", confirm)
    invoke(capsys=capsys, arguments=command, expected=130)
    assert confirm.call_args.kwargs["default"] is False
    assert confirm.call_args.kwargs["danger"] is True
    assert (seeded / FILE_ID).exists()
    confirm.return_value = True
    invoke(capsys=capsys, arguments=command)
    assert not (seeded / FILE_ID).exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["delete", "assets", FILE_ID, "not-found", "--yes"],
        [
            "delete",
            "assets",
            "--untracked",
            "loose.txt",
            "--untracked",
            "absent",
            "--yes",
        ],
    ],
)
def test_all_selectors_resolve_before_deletion(seeded, environment, capsys, arguments):
    before = metadata(environment=environment)
    invoke(capsys=capsys, arguments=arguments, expected=2)
    assert (seeded / FILE_ID).exists() and (seeded / "loose.txt").exists()
    assert metadata(environment=environment) == before


@pytest.mark.parametrize(
    "command",
    [
        ["delete", "assets", FILE_ID, DIRECTORY_ID, "--yes"],
        ["clear", "assets", "--yes"],
    ],
)
def test_partial_failure_preserves_failed_metadata(
    seeded, environment, capsys, monkeypatch, command
):
    real_delete = RepositoryFile.delete

    def fail_one(self):
        if str(self.resource_id) == FILE_ID:
            raise PermissionError("cannot delete")
        return real_delete(self=self)

    monkeypatch.setattr(RepositoryFile, "delete", fail_one)
    result = invoke(capsys=capsys, arguments=command, expected=1)
    assert len(result["failures"]) == 1
    assert result["failures"][0]["identifier"] == FILE_ID
    assert (seeded / FILE_ID).exists()
    assert FILE_ID in metadata(environment=environment)
    assert not (seeded / DIRECTORY_ID).exists()


@pytest.mark.parametrize("include", [False, True])
def test_clear_plan_dry_run_and_execution(seeded, environment, capsys, include):
    before = metadata(environment=environment)

    async def _plan():
        async with environment.make_context() as context:
            return await repositories.plan_clear_repository(
                context=context,
                repository=RepositoryName.ASSETS,
                include_untracked=include,
            )

    plan = asyncio.run(_plan())
    assert plan.tracked_ids == sorted([FILE_ID, DIRECTORY_ID])
    assert plan.missing_ids == [MISSING_ID]
    assert plan.untracked_paths == (["loose-dir", "loose.txt"] if include else [])
    assert metadata(environment=environment) == before
    arguments = ["clear", "assets", *(["--include-untracked"] if include else [])]
    result = invoke(capsys=capsys, arguments=[*arguments, "--dry-run"])
    assert result["dry_run"] and result["include_untracked"] is include
    assert len(result["successes"]) == (5 if include else 3)
    assert metadata(environment=environment) == before
    invoke(capsys=capsys, arguments=[*arguments, "--yes"])
    assert metadata(environment=environment) == {}
    assert (seeded / ".gitkeep").exists()
    assert (seeded / "loose.txt").exists() is (not include)
    assert (seeded / "loose-dir").exists() is (not include)


@pytest.mark.parametrize(
    "arguments, expected",
    [
        (["list"], 0),
        (["show", "assets", FILE_ID], 0),
        (["export", "assets", FILE_ID], 0),
        (["open", "assets", FILE_ID], 0),
        (["delete", "assets", FILE_ID, "--dry-run"], 0),
        (["clear", "assets", "--yes"], 0),
        (["show", "assets", "unknown"], 2),
    ],
)
def test_service_builder_and_engine_disposal(
    seeded, environment, tmp_path, capsys, monkeypatch, arguments, expected
):
    from consortium.server import server_services

    real_builder = server_services.build_server_services
    built_services = []

    def build(
        server_config,
        logging_config,
        log_color,
        server_data_directory=None,
        server_config_yaml_file=None,
    ):
        services = real_builder(
            server_config=server_config,
            logging_config=logging_config,
            log_color=log_color,
            server_data_directory=server_data_directory,
            server_config_yaml_file=server_config_yaml_file,
        )
        built_services.append(services)
        return services

    monkeypatch.setattr(server_services, "build_server_services", build)
    monkeypatch.setattr(repositories, "open_path_in_viewer", Mock())
    if arguments[0] == "export":
        arguments = [*arguments, "--to", str(tmp_path / "exports")]
    if arguments[0] == "open":
        monkeypatch.setattr(
            repositories.tempfile,
            "mkdtemp",
            Mock(return_value=str(tmp_path / "open-copy")),
        )
    with patch.object(
        RepositoryService,
        "load_repository_metadata",
        autospec=True,
        side_effect=RepositoryService.load_repository_metadata,
    ) as load:
        invoke(capsys=capsys, arguments=arguments, expected=expected)
    assert load.call_count >= 1
    assert len(built_services) == 1
    assert not built_services[0].database_service.is_started
    assert environment.contexts[-1].get_server_services.called
    assert not environment.contexts[-1]._database_open


def test_untracked_link_validation(seeded, environment, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("outside")
    links = [
        ("escape", outside),
        ("protected", seeded / ".gitkeep"),
        ("tracked", seeded / FILE_ID),
    ]
    try:
        for name, target in links:
            (seeded / name).symlink_to(target=target)
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")

    async def _check():
        async with environment.make_context() as context:
            services = await context.open_database()
            service = services.assets_repository_service
            await service.load_repository_metadata()
            for name, _target in links:
                with pytest.raises(CLIUsageError):
                    repositories.resolve_untracked_path(
                        repository_service=service, relative_path=name
                    )

    asyncio.run(_check())
    assert outside.read_text() == "outside"


def test_untracked_internal_file_link_is_unlinked(seeded, capsys):
    try:
        (seeded / "alias").symlink_to(target=seeded / "loose.txt")
    except OSError as error:
        pytest.skip(f"Symlinks unavailable: {error}")
    invoke(
        capsys=capsys, arguments=["delete", "assets", "--untracked", "alias", "--yes"]
    )
    assert not (seeded / "alias").is_symlink()
    assert (seeded / "loose.txt").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_untracked_junction_validation(seeded, environment, tmp_path, capsys):
    import _winapi

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    _winapi.CreateJunction(str(seeded / "loose-dir"), str(outside / "back"))
    _winapi.CreateJunction(str(outside), str(seeded / "escape"))
    _winapi.CreateJunction(str(seeded / DIRECTORY_ID), str(seeded / "tracked-alias"))

    async def _check():
        async with environment.make_context() as context:
            services = await context.open_database()
            service = services.assets_repository_service
            await service.load_repository_metadata()
            for path in (
                "escape",
                "escape/keep.txt",
                "escape/back/nested.txt",
                "tracked-alias",
                "tracked-alias/inside.txt",
            ):
                with pytest.raises(CLIUsageError):
                    repositories.resolve_untracked_path(
                        repository_service=service, relative_path=path
                    )

    asyncio.run(_check())
    invoke(
        capsys=capsys,
        arguments=["clear", "assets", "--include-untracked", "--yes"],
        expected=1,
    )
    assert (outside / "keep.txt").read_text() == "keep"
    assert (seeded / ".gitkeep").exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
def test_untracked_internal_junction_is_removed_without_deleting_target(seeded, capsys):
    import _winapi

    _winapi.CreateJunction(str(seeded / "loose-dir"), str(seeded / "alias"))
    invoke(
        capsys=capsys, arguments=["delete", "assets", "--untracked", "alias", "--yes"]
    )
    assert not (seeded / "alias").exists()
    assert (seeded / "loose-dir" / "nested.txt").read_text() == "nested"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows junctions")
@pytest.mark.parametrize("target", ["cycle", "tracked", "valid"])
def test_nested_junctions_are_validated_before_inspection(seeded, capsys, target):
    import _winapi

    container = seeded / "container"
    container.mkdir()
    destination = (
        container
        if target == "cycle"
        else seeded / DIRECTORY_ID
        if target == "tracked"
        else seeded / "loose-dir"
    )
    _winapi.CreateJunction(str(destination), str(container / "linked"))
    result = invoke(
        capsys=capsys,
        arguments=["show", "assets", "--untracked", "container"],
        expected=0 if target == "valid" else 2,
    )
    if target == "valid":
        # What a link points to is not part of the directory.
        assert result["size"] == 0 and result["md5_checksum"]


def test_repo_open_failure_cleans_up_temp_dir(seeded, tmp_path, monkeypatch, capsys):
    temp_root = tmp_path / "open_tmp"
    temp_root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temp_root))
    invoke(capsys=capsys, arguments=["open", "assets", MISSING_ID], expected=1)
    assert list(temp_root.iterdir()) == []


def test_repo_clear_empty_is_noop_without_yes_in_non_tty(environment, capsys):
    result = invoke(capsys=capsys, arguments=["clear", "assets"])
    assert result["successes"] == [] and result["failures"] == []


def test_repo_delete_readonly_untracked_and_tracked_dir(seeded, capsys):
    ro_file = seeded / "ro_loose.txt"
    ro_file.write_text("locked", encoding="utf-8")
    ro_file.chmod(stat.S_IREAD)
    result = invoke(
        capsys=capsys,
        arguments=["delete", "assets", "--untracked", "ro_loose.txt", "--yes"],
    )
    assert len(result["successes"]) == 1 and not ro_file.exists()

    ro_nested = seeded / DIRECTORY_ID / "ro_inside.txt"
    ro_nested.write_text("locked", encoding="utf-8")
    ro_nested.chmod(stat.S_IREAD)
    result = invoke(
        capsys=capsys, arguments=["delete", "assets", DIRECTORY_ID, "--yes"]
    )
    assert len(result["successes"]) == 1 and not (seeded / DIRECTORY_ID).exists()
