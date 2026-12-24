import asyncio
import io
import json
import pathlib
import subprocess
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
import tomlkit
from rich.console import Console

from consortium.server import server_extension_dependency_syncer as syncer

_SYNC_COMMAND = ["uv", "sync", "--all-packages", "--inexact"]
_CHECK_COMMAND = [*_SYNC_COMMAND, "--check"]


@pytest.fixture
def uv_commands(monkeypatch):
    """Stub out everything before the sync step and record the uv commands run.

    The lock always succeeds; set `returncodes[command]` to a list of exit codes, used
    one per run of that command (0 once the list runs out).
    """
    output = io.StringIO()
    monkeypatch.setattr(syncer, "_console", Console(file=output, width=200))
    monkeypatch.setattr(
        syncer,
        "_check_uv_exists",
        lambda: syncer._ExtensionDependencySyncResult.SUCCESS,
    )
    monkeypatch.setattr(syncer, "_read_toml_file", lambda path: tomlkit.document())
    monkeypatch.setattr(
        syncer, "_discover_extensions", MagicMock(return_value=({}, set(), []))
    )
    monkeypatch.setattr(syncer, "_lock_with_degradation", AsyncMock(return_value=[]))

    commands: list[list[str]] = []
    returncodes: dict[tuple[str, ...], list[int]] = {}

    async def run_command(command):
        commands.append(command)
        codes = returncodes.get(tuple(command), [])
        return (codes.pop(0) if codes else 0), "", "uv output"

    monkeypatch.setattr(syncer, "_run_command_async", run_command)
    return commands, returncodes, output


def test_sync_succeeds_without_installing_when_the_environment_is_synced(uv_commands):
    commands, _, _ = uv_commands

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=[]))

    assert result is syncer._ExtensionDependencySyncResult.SUCCESS
    assert commands == [_CHECK_COMMAND]


def test_sync_installs_only_the_accepted_extensions_of_enabled_types(
    uv_commands, monkeypatch
):
    commands, returncodes, _ = uv_commands
    members = {"listener": "ext/listener", "plugin": "ext/plugin", "bad": "ext/bad"}
    monkeypatch.setattr(
        syncer,
        "_discover_extensions",
        MagicMock(return_value=(members, {"plugin"}, [])),
    )
    monkeypatch.setattr(
        syncer,
        "_lock_with_degradation",
        AsyncMock(return_value=["ext/listener", "ext/plugin"]),
    )
    sync = ["uv", "sync", "--inexact", "--package", "consortium"]
    sync += ["--package", "listener"]
    returncodes[(*sync, "--check")] = [1]

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=["plugin"]))

    assert result is syncer._ExtensionDependencySyncResult.RESTART
    assert commands == [[*sync, "--check"], sync, [*sync, "--check"]]


def test_sync_installs_and_restarts_when_the_environment_is_missing_packages(
    uv_commands,
):
    # The lock is unchanged, as after `uv run` in a fresh worktree, but the
    # environment lacks the workspace members' dependencies.
    commands, returncodes, _ = uv_commands
    returncodes[tuple(_CHECK_COMMAND)] = [1]

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=[]))

    assert result is syncer._ExtensionDependencySyncResult.RESTART
    assert commands == [_CHECK_COMMAND, _SYNC_COMMAND, _CHECK_COMMAND]


def test_sync_fails_instead_of_restarting_when_still_out_of_date(uv_commands):
    # Restarting would run the same failing check again in the new server, forever.
    commands, returncodes, output = uv_commands
    returncodes[tuple(_CHECK_COMMAND)] = [2, 2]

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=[]))

    assert result is syncer._ExtensionDependencySyncResult.FAILURE
    assert commands == [_CHECK_COMMAND, _SYNC_COMMAND, _CHECK_COMMAND]
    assert "still reports the environment as out of date" in output.getvalue()
    assert "uv output" in output.getvalue()


def test_sync_fails_when_installing_fails(uv_commands):
    commands, returncodes, output = uv_commands
    returncodes[tuple(_CHECK_COMMAND)] = [1]
    returncodes[tuple(_SYNC_COMMAND)] = [1]

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=[]))

    assert result is syncer._ExtensionDependencySyncResult.FAILURE
    assert commands == [_CHECK_COMMAND, _SYNC_COMMAND]
    assert "Could not install resolved dependencies" in output.getvalue()


def test_restart_command_keeps_the_original_arguments(monkeypatch):
    monkeypatch.setattr(
        syncer.sys,
        "argv",
        ["consortium.py", "server", "--port", "1234", "--database", "sqlite://"],
    )
    root = pathlib.Path("/repo")

    command = syncer._restart_command(root)

    assert command == [
        sys.executable,
        str(root / "consortium.py"),
        "server",
        "--port",
        "1234",
        "--database",
        "sqlite://",
    ]


def _write_pyproject(path: pathlib.Path, members: list[str]) -> tomlkit.TOMLDocument:
    listed = "".join(f'    "{member}",\n' for member in members)
    path.write_text(
        f'[project]\nname = "root"\n\n[tool.uv.workspace]\nmembers = [\n{listed}]\n',
        encoding="utf-8",
    )
    return tomlkit.parse(path.read_text(encoding="utf-8"))


def test_set_workspace_members_leaves_the_file_alone_when_unchanged(
    tmp_path, monkeypatch
):
    pyproject = tmp_path / "pyproject.toml"
    data = _write_pyproject(pyproject, ["a", "b"])
    write = MagicMock()
    monkeypatch.setattr(syncer, "_write_toml_file", write)

    syncer._set_workspace_members(data, pyproject, ["b", "a"])

    write.assert_not_called()


def test_set_workspace_members_writes_the_sorted_list_when_changed(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    data = _write_pyproject(pyproject, ["a", "b"])

    syncer._set_workspace_members(data, pyproject, ["c", "a"])

    written = tomlkit.parse(pyproject.read_text(encoding="utf-8"))
    assert list(written["tool"]["uv"]["workspace"]["members"]) == ["a", "c"]


def test_set_workspace_members_creates_the_workspace_table(tmp_path):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text('[project]\nname = "root"\n', encoding="utf-8")
    data = tomlkit.parse(pyproject.read_text(encoding="utf-8"))

    syncer._set_workspace_members(data, pyproject, [])

    written = tomlkit.parse(pyproject.read_text(encoding="utf-8"))
    assert list(written["tool"]["uv"]["workspace"]["members"]) == []


def _write_extension(root: pathlib.Path, folder: str, project: str) -> None:
    directory = root / "extensions" / folder
    directory.mkdir(parents=True)
    (directory / "manifest.json").write_text(
        json.dumps({"entry_point": "plugin:Plugin", "enabled": True, "type": "plugin"})
    )
    (directory / "pyproject.toml").write_text(
        f'[project]\nname = "{folder}"\nversion = "0"\n{project}\n'
    )


# uv refuses these for the whole workspace, or reports them in a way that does not say
# which extension is at fault.
@pytest.mark.parametrize(
    "project",
    [
        'dependencies = ["requests => 2"]',
        'dependencies = "requests"',
        "dependencies = [2]",
        'requires-python = "<3.14"',
        'requires-python = "three"',
        "requires-python = 3.14",
    ],
)
def test_an_extension_that_uv_cannot_resolve_is_left_out(tmp_path, project):
    _write_extension(tmp_path, "bad", project)
    _write_extension(
        tmp_path,
        "good",
        "dependencies = [\"requests>=2; sys_platform == 'win32'\"]\n"
        'requires-python = ">=3.13"',
    )

    names, _, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[],
    )

    assert names == {"good": "extensions/good"}
    assert [failure.member for failure in failures] == ["extensions/bad"]


_UNSATISFIABLE = """error: No solution found when resolving dependencies
  cause: Because no-such-package was not found in the cache and {name} depends on no-such-package==1, we can conclude that {name}'s requirements are unsatisfiable.
"""


# `uv lock` fails with `output` for as long as `bad` is a member of the workspace.
def _lock(monkeypatch, tmp_path, names, bad, output):
    pyproject = tmp_path / "pyproject.toml"
    data = _write_pyproject(pyproject, [])
    failures = []

    async def uv_lock():
        members = tomlkit.parse(pyproject.read_text())["tool"]["uv"]["workspace"]
        return (1, output) if bad in members["members"] else (0, "")

    monkeypatch.setattr(syncer, "_uv_lock", uv_lock)
    accepted = asyncio.run(
        syncer._lock_with_degradation(
            pyproject_toml_data=data,
            pyproject_toml_file=pyproject,
            name_to_member_map=names,
            failures=failures,
        )
    )
    return accepted, [failure.member for failure in failures]


@pytest.mark.parametrize(
    "output",
    [
        _UNSATISFIABLE.format(name="acme-report-pdf"),
        "error: Failed to parse: `C:\\repo\\ext\\report_pdf\\pyproject.toml`",
        "error: Failed to build `acme-report-pdf @ file:///repo/ext/report_pdf`",
        # Names the missing path only, so each extension is tried in turn.
        "error: Distribution not found at: file:///repo/nope",
    ],
    ids=["name", "path", "build", "unnamed"],
)
def test_only_the_extension_at_fault_is_dropped(monkeypatch, tmp_path, output):
    # The name and folder of each of the others are part of those of the one at fault.
    names = {
        "acme-report": "ext/report",
        "pdf": "ext/rep",
        "acme-report-pdf": "ext/report_pdf",
    }

    accepted, dropped = _lock(
        monkeypatch, tmp_path, names=names, bad="ext/report_pdf", output=output
    )

    assert accepted == ["ext/rep", "ext/report"]
    assert dropped == ["ext/report_pdf"]


# uv prints the normalized name, or the name as the project spells it.
@pytest.mark.parametrize("name", ["acme-report", "Acme.Report", "acme_report"])
def test_an_extension_is_found_by_any_spelling_of_its_name(monkeypatch, tmp_path, name):
    accepted, dropped = _lock(
        monkeypatch,
        tmp_path,
        names={"acme-report": "ext/a", "acme-other": "ext/b"},
        bad="ext/a",
        output=f"error: Failed to build {name}. {_UNSATISFIABLE.format(name=name)}",
    )

    assert (accepted, dropped) == (["ext/b"], ["ext/a"])


# `kill` and `docker stop` signal the process that was started, not the restarted server.
@pytest.mark.skipif(sys.platform == "win32", reason="Windows starts a second process")
def test_the_restarted_server_gets_the_signals_sent_to_the_process():
    server = (
        "import signal, sys\n"
        "signal.signal(signal.SIGTERM, lambda *_: sys.exit('stopped'))\n"
        "print('running', flush=True)\n"
        "signal.pause()\n"
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import asyncio\n"
            "from consortium.server import server_extension_dependency_syncer as syncer\n"
            f"command = {[sys.executable, '-c', server]!r}\n"
            "syncer._restart_command = lambda consortium_root_path: command\n"
            "asyncio.run(syncer._restart_into_server())",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for line in process.stdout:
            if line == "running\n":
                process.terminate()
        assert process.communicate(timeout=30)[1].endswith("stopped\n")
    finally:
        process.kill()
