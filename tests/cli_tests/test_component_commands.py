import ast
import io
import json
import pathlib
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.operations import components, installation, manifests, scaffolding
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.models.component_models import ComponentManifestModel
from consortium.server.services.paths_service import PathsService


@pytest.fixture
def component_root(tmp_path, monkeypatch):
    directory = tmp_path / "components"
    monkeypatch.setattr(
        CLIContext,
        "paths_service",
        property(
            lambda self: SimpleNamespace(
                components_directory=directory,
                consortium_root=tmp_path,
                release_json_file=PathsService().release_json_file,
            )
        ),
    )
    monkeypatch.setattr(
        CLIContext,
        "get_server_services",
        Mock(side_effect=AssertionError("Server services must not be built")),
    )
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: False)
    acquisition = tmp_path / "acquisition"
    acquisition.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(acquisition))
    return directory


def project(directory, kind="plugin", enabled=True, extra=None):
    directory.mkdir(parents=True, exist_ok=True)
    data = {"entry_point": "entry:Component", "enabled": enabled}
    if kind is not None:
        data["type"] = kind
    data.update(extra or {})
    (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    (directory / "entry.py").write_text(
        "raise AssertionError('Component must not be imported')\n", encoding="utf-8"
    )
    return directory


def invoke(capsys, arguments):
    code = run(argv=["component", *arguments, "--json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_component_help(capsys):
    with pytest.raises(SystemExit) as error:
        run(argv=["component", "--help"])
    assert error.value.code == 0
    text = capsys.readouterr().out
    assert "install" in text and "create" in text
    assert "browse" in text


def test_discovery_filters_invalid_and_dependencies(component_root, capsys):
    first = project(directory=component_root / "plugins" / "a")
    (first / "pyproject.toml").write_text(
        '[project]\ndependencies = ["example>=1"]\n', encoding="utf-8"
    )
    broken = project(directory=component_root / "plugins" / "broken")
    (broken / "manifest.json").write_bytes(b"\xff")
    second = project(
        directory=component_root / "listeners" / "nested" / "b",
        kind="listener",
        enabled=False,
    )
    (second / "pyproject.toml").write_text("invalid toml [", encoding="utf-8")
    project(directory=component_root / "plugins" / ".consortium_stage_x" / "hidden")
    project(directory=component_root / "plugins" / "__pycache__" / "hidden")
    project(directory=component_root / "agents" / "wrong", kind="plugin")
    code, envelope = invoke(capsys=capsys, arguments=["list"])
    assert code == 0 and envelope["ok"]
    assert [value["identifier"] for value in envelope["result"]] == [
        "agents/wrong",
        "listeners/nested/b",
        "plugins/a",
        "plugins/broken",
    ]
    assert envelope["result"][2]["dependencies"] == ["example>=1"]
    assert envelope["result"][0]["valid"] is False
    for flags, identifiers in [
        (["--type", "plugin", "--state", "enabled"], ["plugins/a"]),
        (["--state", "disabled"], ["listeners/nested/b"]),
        (["--state", "invalid"], ["agents/wrong", "plugins/broken"]),
    ]:
        code, envelope = invoke(capsys=capsys, arguments=["list", *flags])
        assert code == 0
        assert [value["identifier"] for value in envelope["result"]] == identifiers


def test_static_show_and_explicit_load(component_root, capsys):
    directory = project(directory=component_root / "plugins" / "metadata")
    code, envelope = invoke(capsys=capsys, arguments=["show", "plugins\\metadata"])
    assert code == 0
    assert envelope["result"]["manifest"]["type"] == "plugin"
    (directory / "sibling.py").write_text("NAME = 'Loaded'\n", encoding="utf-8")
    (directory / "entry.py").write_text(
        "from .sibling import NAME\nclass Component:\n    name = NAME\n    label = 'test.label'\n    authors = {'A'}\n    autostart = True\n",
        encoding="utf-8",
    )
    code, envelope = invoke(capsys=capsys, arguments=["show", "metadata", "--load"])
    assert code == 0
    assert envelope["result"]["metadata"]["name"] == "Loaded"
    assert envelope["result"]["metadata"]["authors"] == ["A"]
    (directory / "manifest.json").write_text("[invalid", encoding="utf-8")
    code, envelope = invoke(capsys=capsys, arguments=["show", "metadata"])
    assert code == 0 and not envelope["result"]["component"]["valid"]
    code, envelope = invoke(capsys=capsys, arguments=["show", "metadata", "--load"])
    assert code == 1 and not envelope["ok"]


def test_manifest_read_write_and_preserving_toggle(tmp_path):
    path = tmp_path / "manifest.json"
    manifests.write_manifest(
        manifest_path=path,
        manifest=ComponentManifestModel(entry_point="entry:Component", enabled=False),
    )
    assert path.read_bytes().endswith(b"\n")
    assert "type" not in json.loads(path.read_text(encoding="utf-8"))
    data = {
        "entry_point": "entry:Component",
        "enabled": False,
        "custom": {"preserved": [1]},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    assert manifests.set_manifest_enabled(manifest_path=path, enabled=True)
    assert json.loads(path.read_text(encoding="utf-8")) == {**data, "enabled": True}
    assert not manifests.set_manifest_enabled(manifest_path=path, enabled=True)
    assert not path.with_suffix(".json.tmp").exists()
    path.write_text("[]", encoding="utf-8")
    with pytest.raises(CLIOperationError):
        manifests.set_manifest_enabled(manifest_path=path, enabled=True)


@pytest.mark.parametrize(
    "content",
    [
        b"\xff",
        b"bad json",
        b"[]",
        b'{"entry_point":"../escape:X","enabled":true}',
        b'{"entry_point":"entry:X","enabled":true,"type":null}',
    ],
)
def test_invalid_manifest_errors(tmp_path, content):
    path = tmp_path / "manifest.json"
    path.write_bytes(content)
    model, error = manifests.read_manifest(manifest_path=path)
    assert model is None and error


def test_enable_disable_batch_idempotence_and_dry_run(component_root, capsys):
    directory = project(directory=component_root / "plugins" / "one", enabled=False)
    project(directory=component_root / "plugins" / "invalid", extra={"unexpected": 1})
    code, result = invoke(capsys=capsys, arguments=["enable", "one", "--dry-run"])
    assert code == 0 and result["result"]["successes"][0]["changed"]
    assert not json.loads((directory / "manifest.json").read_text(encoding="utf-8"))[
        "enabled"
    ]
    code, result = invoke(
        capsys=capsys, arguments=["enable", "one", "plugins/one", "invalid"]
    )
    assert code == 1 and len(result["result"]["successes"]) == 1
    assert len(result["errors"]) == 1
    code, result = invoke(capsys=capsys, arguments=["enable", "one"])
    assert code == 0 and not result["result"]["successes"][0]["changed"]
    assert run(argv=["component", "disable", "one"]) == 0
    assert "Disabled plugins/one in its manifest." in capsys.readouterr().out
    assert run(argv=["component", "disable", "one"]) == 0
    assert "already disabled in its manifest" in capsys.readouterr().out


def test_resolution_errors_precede_any_mutation(component_root, capsys):
    first = project(directory=component_root / "plugins" / "same", enabled=False)
    project(directory=component_root / "listeners" / "same", kind="listener")
    for selector in ("same", "missing"):
        code, result = invoke(
            capsys=capsys, arguments=["enable", "plugins/same", selector]
        )
        assert code == 2 and not result["ok"]
        if selector == "same":
            assert "plugins/same" in result["errors"][0]["message"]
            assert "listeners/same" in result["errors"][0]["message"]
    assert not json.loads((first / "manifest.json").read_text(encoding="utf-8"))[
        "enabled"
    ]


def test_uninstall_confirmation_invalid_dry_run_and_partial_failure(
    component_root, capsys, monkeypatch
):
    first = project(directory=component_root / "plugins" / "one")
    second = project(directory=component_root / "plugins" / "broken")
    (second / "manifest.json").write_text("broken", encoding="utf-8")
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one"])
    assert code == 2 and first.exists()
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one", "--dry-run"])
    assert code == 0 and first.exists()
    original = components.rmtree_clearing_readonly

    def remove(path):
        if path == second:
            raise PermissionError("locked")
        original(path=path)

    with monkeypatch.context() as patch:
        patch.setattr(components, "rmtree_clearing_readonly", remove)
        code, result = invoke(
            capsys=capsys, arguments=["uninstall", "one", "broken", "--yes"]
        )
    assert code == 1 and len(result["errors"]) == 1
    assert not first.exists() and second.exists()
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "broken", "--yes"])
    assert code == 0 and not second.exists()


@pytest.mark.parametrize("kind", ["plugin", "event-hook", "listener", "agent"])
def test_create_safe_templates_all_types(component_root, capsys, kind):
    name = 'Quoted "Name" line\nnext'
    code, result = invoke(
        capsys=capsys,
        arguments=[
            "create",
            kind,
            name,
            "--description",
            'Text " \\ \n %%NAME%%',
            "--label",
            'Label"\\\n',
            "--author",
            'Author " \\ \n',
        ],
    )
    assert code == 0 and result["ok"]
    directory = pathlib.Path(result["result"]["destination"])
    model = ComponentManifestModel.model_validate_json(
        (directory / "manifest.json").read_bytes()
    )
    assert model.type == kind
    for filename in directory.glob("*.py"):
        ast.parse(filename.read_text(encoding="utf-8"))
    entry = directory / (model.entry_point.split(":")[0] + ".py")
    tree = ast.parse(entry.read_text(encoding="utf-8"))
    assignments = {
        statement.targets[0].id: statement.value
        for node in tree.body
        if isinstance(node, ast.ClassDef)
        for statement in node.body
        if isinstance(statement, ast.Assign)
    }
    assert ast.literal_eval(assignments["name"]) == name
    assert ast.literal_eval(assignments["description"]) == 'Text " \\ \n %%NAME%%'
    assert ast.literal_eval(assignments["authors"]) == {'Author " \\ \n'}
    assert ast.literal_eval(
        assignments["compatible_framework_version"]
    ) == scaffolding.default_compatible_framework_version(
        release_json_file=PathsService().release_json_file
    )
    code, load_result = invoke(
        capsys=capsys, arguments=["show", result["result"]["identifier"], "--load"]
    )
    assert code == 0 and load_result["ok"]
    assert load_result["result"]["metadata"]["name"] == name
    code, _result = invoke(capsys=capsys, arguments=["create", kind, name])
    assert code == 1


def test_create_dependencies_mock_and_dry_run(component_root, capsys, monkeypatch):
    add = Mock()
    monkeypatch.setattr(scaffolding, "add_component_dependencies", add)
    code, result = invoke(
        capsys=capsys,
        arguments=[
            "create",
            "plugin",
            "Test Name",
            "--dependency",
            "example>=1",
            "--dry-run",
        ],
    )
    destination = pathlib.Path(result["result"]["destination"])
    assert code == 0 and not component_root.exists()
    add.assert_not_called()
    code, _result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Test Name", "--dependency", "example>=1"],
    )
    assert code == 0
    add.assert_called_once()
    assert add.call_args.kwargs["dependencies"] == ["example>=1"]
    assert add.call_args.kwargs["project_directory"] != destination
    assert "dependencies = []" in (destination / "pyproject.toml").read_text(
        encoding="utf-8"
    )

    # Failed uv add inside staging leaves no destination directory behind
    fail_add = Mock(side_effect=CLIOperationError("uv failed"))
    monkeypatch.setattr(scaffolding, "add_component_dependencies", fail_add)
    code, _result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Failed Dep", "--dependency", "bad-pkg"],
    )
    assert code == 1
    assert not (component_root / "plugins" / "failed_dep").exists()


def test_dependency_helper_uses_uv(tmp_path, monkeypatch):
    runner = Mock()
    monkeypatch.setattr(scaffolding.subprocess, "run", runner)
    (tmp_path / "uv.lock").write_text("temp", encoding="utf-8")
    scaffolding.add_component_dependencies(
        project_directory=tmp_path, dependencies=["example>=1"]
    )
    assert runner.call_args.args[0] == [
        "uv",
        "add",
        "--no-sync",
        "--directory",
        str(tmp_path),
        "--",
        "example>=1",
    ]
    assert not (tmp_path / "uv.lock").exists()


@pytest.mark.parametrize(
    "arguments",
    [
        ["create"],
        ["create", "plugin"],
        ["install"],
        ["create", "--interactive"],
        ["install", "--interactive"],
        ["create", "agent", "test", "--autostart"],
        ["create", "plugin", "test", "--event-type", "UNKNOWN"],
        ["create", "event-hook", "test", "--event-type", "UNKNOWN"],
        ["create", "plugin", "../escape"],
        ["create", "plugin", "foo\\bar"],
        ["list", "--type", "unknown"],
        ["show"],
    ],
)
def test_usage_json_errors(component_root, capsys, arguments):
    code, result = invoke(capsys=capsys, arguments=arguments)
    assert code == 2 and result["ok"] is False and result["errors"]
    assert not component_root.exists()


def test_install_local_single_collision_rename_and_dry_run(
    component_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "source")
    (source / ".git").mkdir()
    (source / ".git" / "ignored").write_text("ignored", encoding="utf-8")
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--name", "renamed", "--dry-run"],
    )
    assert code == 0 and not component_root.exists()
    assert result["result"]["plan"][0]["identifier"] == "plugins/renamed"
    code, _result = invoke(
        capsys=capsys, arguments=["install", str(source), "--name", "renamed"]
    )
    assert code == 0
    destination = component_root / "plugins" / "renamed"
    assert (destination / "manifest.json").exists() and not (
        destination / ".git"
    ).exists()
    code, _result = invoke(
        capsys=capsys, arguments=["install", str(source), "--name", "renamed"]
    )
    assert code == 1
    assert not list(component_root.rglob(".consortium_stage_*"))


def test_install_selection_and_preflight(component_root, tmp_path, capsys):
    source = tmp_path / "source"
    project(directory=source / "a")
    project(directory=source / "b", kind="listener")
    for flags in (
        [],
        ["--select", "missing"],
        ["--all", "--name", "one"],
        ["--select", "a", "--all"],
    ):
        code, result = invoke(capsys=capsys, arguments=["install", str(source), *flags])
        assert code == 2 and not result["ok"]
    assert not component_root.exists()
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--select", "a", "--select", "a"],
    )
    assert code == 0 and len(result["result"]["successes"]) == 1
    code, _result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 1
    assert not (component_root / "listeners" / "b").exists()
    code, result = invoke(
        capsys=capsys, arguments=["install", str(source), "--select", "b"]
    )
    assert code == 0 and result["ok"]


@pytest.mark.parametrize(
    ("declared", "supplied", "invalid", "allow", "exit_code"),
    [
        ("plugin", None, False, False, 0),
        (None, "agent", False, False, 0),
        (None, None, False, False, 2),
        ("plugin", "plugin", False, False, 0),
        ("plugin", "agent", False, False, 2),
        ("plugin", "agent", True, True, 2),
        ("plugin", None, True, True, 0),
        (None, "listener", True, True, 0),
        (None, None, True, True, 2),
        ("plugin", None, True, False, 1),
    ],
)
def test_install_type_resolution_matrix(
    component_root, tmp_path, capsys, declared, supplied, invalid, allow, exit_code
):
    source = project(
        directory=tmp_path / "source",
        kind=declared,
        extra={"unexpected": 1} if invalid else None,
    )
    flags = ["--type", supplied] if supplied else []
    if allow:
        flags.append("--allow-invalid")
    code, result = invoke(capsys=capsys, arguments=["install", str(source), *flags])
    assert code == exit_code
    assert result["ok"] is (exit_code == 0)


def test_install_batch_failure_preserves_success_and_cleans_staging(
    component_root, tmp_path, capsys, monkeypatch
):
    source = tmp_path / "source"
    project(directory=source / "a")
    project(directory=source / "b")
    original = installation.shutil.copytree

    def copy(src, dst, ignore, dirs_exist_ok):
        if src.name == "b":
            (dst / "partial").write_text("partial", encoding="utf-8")
            raise OSError("copy failed")
        return original(src=src, dst=dst, ignore=ignore, dirs_exist_ok=dirs_exist_ok)

    monkeypatch.setattr(installation.shutil, "copytree", copy)
    code, result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 1 and len(result["errors"]) == 1
    assert (component_root / "plugins" / "a" / "manifest.json").exists()
    assert not (component_root / "plugins" / "b").exists()
    assert not list(component_root.rglob(".consortium_stage_*"))


@pytest.mark.parametrize(
    "name", ["../escape", "/absolute", "C:/drive", "..\\escape", "safe/../../escape"]
)
@pytest.mark.parametrize("archive_kind", ["zip", "tar"])
def test_archive_rejects_traversal(tmp_path, name, archive_kind):
    archive_path = tmp_path / "archive"
    if archive_kind == "zip":
        with zipfile.ZipFile(archive_path, "w") as archive:
            archive.writestr(name, "bad")
    else:
        with tarfile.open(name=archive_path, mode="w") as archive:
            member = tarfile.TarInfo(name=name)
            member.size = 3
            archive.addfile(tarinfo=member, fileobj=io.BytesIO(b"bad"))
    with pytest.raises(CLIOperationError):
        installation.extract_archive(
            archive_path=archive_path, destination=tmp_path / "extract"
        )
    assert not (tmp_path / "extract").exists()


@pytest.mark.parametrize("link_kind", ["zip", "tar-symlink", "tar-hardlink"])
def test_archive_rejects_links(tmp_path, link_kind):
    archive_path = tmp_path / "archive"
    if link_kind == "zip":
        with zipfile.ZipFile(archive_path, "w") as archive:
            member = zipfile.ZipInfo("link")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, "../../escape")
    else:
        with tarfile.open(name=archive_path, mode="w") as archive:
            member = tarfile.TarInfo(name="link")
            member.type = (
                tarfile.SYMTYPE if link_kind == "tar-symlink" else tarfile.LNKTYPE
            )
            member.linkname = "../../escape"
            archive.addfile(tarinfo=member)
    with pytest.raises(CLIOperationError, match="link"):
        installation.extract_archive(
            archive_path=archive_path, destination=tmp_path / "extract"
        )


def test_mocked_git_acquisition_ref_and_cleanup(
    component_root, tmp_path, capsys, monkeypatch
):
    calls = []

    def git(args, check, capture_output, text):
        calls.append(args)
        if args[1] == "clone":
            project(directory=pathlib.Path(args[-1]) / "git_component")

    monkeypatch.setattr(installation.subprocess, "run", git)
    code, result = invoke(
        capsys=capsys,
        arguments=["install", "https://example.test/repo.git", "--ref", "abc123"],
    )
    assert code == 0 and result["ok"]
    assert calls[0][1:4] == ["clone", "--depth", "1"]
    assert calls[1][-1] == "abc123" and calls[2][-1] == "FETCH_HEAD"
    assert not list((tmp_path / "acquisition").iterdir())


def test_mocked_http_archive_acquisition_cleanup(
    component_root, tmp_path, capsys, monkeypatch
):
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "repo/http_component/manifest.json",
            json.dumps(
                {"entry_point": "entry:Component", "enabled": True, "type": "plugin"}
            ),
        )
    fetch = Mock(return_value=io.BytesIO(payload.getvalue()))
    monkeypatch.setattr(installation.urllib.request, "urlopen", fetch)
    code, result = invoke(
        capsys=capsys,
        arguments=["install", "https://example.test/components.zip", "--dry-run"],
    )
    assert code == 0 and result["ok"]
    assert not component_root.exists()
    assert not list((tmp_path / "acquisition").iterdir())
    fetch.assert_called_once_with("https://example.test/components.zip", timeout=60)


@pytest.mark.parametrize(
    ("source", "kind"),
    [
        ("git@example.test:repo", "git"),
        ("ssh://example.test/repo", "git"),
        ("https://example.test/repo.git", "git"),
        ("https://example.test/files.tar.xz?download=1", "archive"),
    ],
)
def test_source_detection(source, kind):
    assert installation.detect_source_kind(source=source) == kind


def test_ambiguous_source_and_missing_manifest(component_root, tmp_path, capsys):
    with pytest.raises(CLIUsageError, match="--source-kind"):
        installation.detect_source_kind(source="https://example.test/repository")
    empty = tmp_path / "empty"
    empty.mkdir()
    code, _result = invoke(capsys=capsys, arguments=["install", str(empty)])
    assert code == 2


def test_stage_collision_recheck_and_failure_cleanup(tmp_path):
    destination = tmp_path / "destination"

    def populate(staged):
        (staged / "file").write_text("staged", encoding="utf-8")
        destination.mkdir()
        (destination / "file").write_text("raced", encoding="utf-8")

    with pytest.raises(CLIOperationError, match="already exists"):
        installation.stage_and_place_directory(
            staging_parent=tmp_path, populate=populate, destination=destination
        )
    assert (destination / "file").read_text(encoding="utf-8") == "raced"
    assert not list(tmp_path.glob(".consortium_stage_*"))


def test_interactive_create_and_uninstall_cancellation(
    component_root, capsys, monkeypatch
):
    from consortium.cli.ui import widgets

    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="plugin"))
    monkeypatch.setattr(
        widgets,
        "prompt_text",
        Mock(side_effect=["interactive", "", "", "0.1.0", ">=0.1.0a1", "", ""]),
    )
    monkeypatch.setattr(widgets, "confirm", Mock(side_effect=[False, False]))
    code, _result = invoke(capsys=capsys, arguments=["create", "--interactive"])
    assert code == 130 and not component_root.exists()
    project(directory=component_root / "plugins" / "one")
    monkeypatch.setattr(widgets, "confirm", Mock(return_value=False))
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one"])
    assert code == 130
    widgets.confirm.assert_called_with(
        message="Uninstall plugins/one?", default=False, danger=True
    )


def test_noninteractive_imports_remain_lazy(tmp_path):
    code = """
import sys
from consortium.cli.main import run
from consortium.cli.context import CLIContext
from types import SimpleNamespace
from pathlib import Path
CLIContext.paths_service = property(lambda self: SimpleNamespace(components_directory=Path(sys.argv[1])))
assert run(argv=['component', 'list', '--json']) == 0
for name in ('consortium.cli.ui.widgets', 'consortium.server.server_services', 'consortium.server.server_singletons', 'sqlalchemy.ext.asyncio'):
    assert name not in sys.modules, name
"""
    result = subprocess.run(
        [sys.executable, "-c", code, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ok"]


@pytest.mark.parametrize("declared", [None, [], {}, "unknown"])
def test_install_invalid_declared_types_are_usage_errors(
    component_root, tmp_path, capsys, declared
):
    source = project(directory=tmp_path / "source", extra={"type": declared})
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--type", "plugin", "--allow-invalid"],
    )
    assert code == 2 and not result["ok"]
    assert not component_root.exists()


def test_install_all_places_all_selected_components(component_root, tmp_path, capsys):
    source = tmp_path / "source"
    project(directory=source / "one")
    project(directory=source / "two", kind="event-hook")
    code, result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 0 and len(result["result"]["successes"]) == 2
    assert (component_root / "plugins" / "one" / "manifest.json").exists()
    assert (component_root / "event_hooks" / "two" / "manifest.json").exists()


def test_remote_failures_clean_acquisition_directories(
    component_root, tmp_path, capsys, monkeypatch
):
    def fail_git(args, check, capture_output, text):
        pathlib.Path(args[-1]).mkdir()
        raise subprocess.CalledProcessError(
            returncode=1, cmd=args, stderr="unavailable"
        )

    monkeypatch.setattr(installation.subprocess, "run", fail_git)
    code, result = invoke(capsys=capsys, arguments=["install", "git@example.test:repo"])
    assert code == 1 and not result["ok"]
    assert not list((tmp_path / "acquisition").iterdir())
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr("../escape", "bad")
    monkeypatch.setattr(
        installation.urllib.request,
        "urlopen",
        Mock(return_value=io.BytesIO(payload.getvalue())),
    )
    code, result = invoke(
        capsys=capsys, arguments=["install", "https://example.test/components.zip"]
    )
    assert code == 1 and not result["ok"]
    assert not list((tmp_path / "acquisition").iterdir())
    assert not component_root.exists()


def test_create_specific_options(component_root, capsys):
    from consortium.framework.event_hooks import EventType

    code, result = invoke(
        capsys=capsys, arguments=["create", "plugin", "auto", "--autostart"]
    )
    assert code == 0
    assert "autostart = True" in (
        pathlib.Path(result["result"]["destination"]) / "plugin.py"
    ).read_text(encoding="utf-8")
    event_name = next(iter(EventType.__members__))
    code, result = invoke(
        capsys=capsys,
        arguments=["create", "event-hook", "event", "--event-type", event_name],
    )
    assert code == 0
    text = (pathlib.Path(result["result"]["destination"]) / "event_hook.py").read_text(
        encoding="utf-8"
    )
    assert f"EventType.{event_name}" in text
    ast.parse(text)


def test_interactive_install_plan_confirmation_and_missing_type(
    component_root, tmp_path, capsys, monkeypatch
):
    from consortium.cli.ui import widgets

    source = tmp_path / "source"
    project(directory=source / "one", kind=None)
    project(directory=source / "two", kind="agent")
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    monkeypatch.setattr(
        widgets, "prompt_text", Mock(side_effect=[str(source), "renamed"])
    )
    monkeypatch.setattr(widgets, "select_many", Mock(return_value=["one"]))
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="listener"))
    confirmation = Mock(return_value=False)
    monkeypatch.setattr(widgets, "confirm", confirmation)
    code, result = invoke(capsys=capsys, arguments=["install", "--interactive"])
    assert code == 130 and not result["ok"]
    assert not component_root.exists()
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value="renamed"))
    confirmation.return_value = True
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--select", "one", "--interactive"],
    )
    assert code == 0 and result["ok"]
    assert (component_root / "listeners" / "renamed" / "manifest.json").exists()


def test_interactive_create_confirms_before_writing(
    component_root, capsys, monkeypatch
):
    from consortium.cli.ui import widgets

    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)

    def confirm(message, default, danger):
        assert not component_root.exists()
        return True

    monkeypatch.setattr(widgets, "prompt_text", Mock(side_effect=["", ""]))
    monkeypatch.setattr(widgets, "confirm", confirm)
    code, result = invoke(
        capsys=capsys,
        arguments=[
            "create",
            "plugin",
            "interactive",
            "--label",
            "test",
            "--description",
            "description",
            "--version",
            "1.0.0",
            "--compatible-framework-version",
            ">=0.1.0",
            "--interactive",
        ],
    )
    assert code == 0 and result["ok"]
    assert (component_root / "plugins" / "interactive" / "manifest.json").exists()


@pytest.mark.parametrize(
    "name",
    [
        "../escape",
        "nested/path",
        "nested\\path",
        "..",
        "class",
        "nul",
        "COM1",
        "123name",
    ],
)
def test_destination_name_validation(name):
    with pytest.raises(CLIUsageError):
        installation.validate_destination_name(name=name)


def test_root_manifest_git_and_archive_derive_name_from_source(
    component_root, tmp_path, capsys, monkeypatch
):
    def fake_git(args, check, capture_output, text):
        if args[1] == "clone":
            project(directory=pathlib.Path(args[-1]))

    monkeypatch.setattr(installation.subprocess, "run", fake_git)
    code, result = invoke(
        capsys=capsys,
        arguments=["install", "https://example.test/my-cool-plugin.git", "--dry-run"],
    )
    assert code == 0
    assert result["result"]["plan"][0]["identifier"] == "plugins/my_cool_plugin"

    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(
                {"entry_point": "entry:Component", "enabled": True, "type": "plugin"}
            ),
        )
    monkeypatch.setattr(
        installation.urllib.request,
        "urlopen",
        Mock(return_value=io.BytesIO(payload.getvalue())),
    )
    code, result = invoke(
        capsys=capsys,
        arguments=["install", "https://example.test/my-archive.tar.gz", "--dry-run"],
    )
    assert code == 0
    assert result["result"]["plan"][0]["identifier"] == "plugins/my_archive"


def test_component_trailing_slash_nested_fixture_nonexistent_local_and_text_output(
    component_root, tmp_path, capsys
):
    directory = project(directory=component_root / "plugins" / "alpha")
    # Nested fixture manifest inside a component is ignored by discovery
    project(directory=directory / "tests" / "fixture")
    code, result = invoke(capsys=capsys, arguments=["list"])
    assert code == 0
    assert [item["identifier"] for item in result["result"]] == ["plugins/alpha"]

    # Trailing slash selector works
    code, result = invoke(capsys=capsys, arguments=["show", "plugins/alpha/"])
    assert code == 0 and result["result"]["component"]["identifier"] == "plugins/alpha"

    # Non-JSON show and create render readable text, not raw JSON
    assert run(argv=["component", "show", "plugins/alpha"]) == 0
    show_out = capsys.readouterr().out
    assert "Identifier: plugins/alpha" in show_out
    assert not show_out.lstrip().startswith("{")

    assert run(argv=["component", "create", "plugin", "Readable", "--dry-run"]) == 0
    create_out = capsys.readouterr().out
    assert "Dry run: would create plugins/readable" in create_out
    assert not create_out.lstrip().startswith("{")

    # Nonexistent local path reports local directory error rather than source-kind error
    missing = tmp_path / "no_such_dir"
    code, result = invoke(capsys=capsys, arguments=["install", str(missing)])
    assert code == 2
    assert "Local source is not a directory" in result["errors"][0]["message"]


def test_uninstall_removes_readonly_files(component_root, capsys):
    directory = project(directory=component_root / "plugins" / "ro_comp")
    ro_file = directory / "locked.txt"
    ro_file.write_text("locked", encoding="utf-8")
    ro_file.chmod(stat.S_IREAD)
    code, result = invoke(capsys=capsys, arguments=["uninstall", "ro_comp", "--yes"])
    assert code == 0 and result["ok"]
    assert not directory.exists()
