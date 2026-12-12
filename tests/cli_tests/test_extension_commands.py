import ast
import io
import json
import pathlib
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.operations import installation
from consortium.cli.output import CLIOperationError
from consortium.cli.ui import widgets
from consortium.server.models.extension_models import ExtensionManifestModel
from consortium.server.services.paths_service import PathsService

PLUGIN_MANIFEST = {"entry_point": "entry:Extension", "enabled": True, "type": "plugin"}


@pytest.fixture
def extension_root(tmp_path, monkeypatch):
    """Points the extension commands at an empty extensions directory.

    The extensions directory is fixed under the project root, and `show --load` imports
    an extension by its path relative to that root. A copy of the root under
    `tmp_path` would put a second `consortium` package next to the real one, so the
    paths the commands read are replaced instead.
    """
    directory = tmp_path / "extensions"
    monkeypatch.setattr(
        CLIContext,
        "paths_service",
        property(
            lambda self: SimpleNamespace(
                extensions_directory=directory,
                consortium_root=tmp_path,
                release_json_file=PathsService().release_json_file,
            )
        ),
    )
    # Extension commands work on files alone; building server services would load
    # every extension and open a database.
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


@pytest.fixture
def acquisition_directory(extension_root):
    return extension_root.parent / "acquisition"


@pytest.fixture
def remote(monkeypatch):
    """Fakes the processes (git, uv) and downloads the extension commands use.

    Set `clone` to populate a cloned directory, `archive` to the bytes a download
    returns, and `fail` to make every process exit with an error.
    """
    state = SimpleNamespace(commands=[], urls=[], clone=None, archive=b"", fail=False)

    def fake_run(args, **_kwargs):
        args = list(args)
        state.commands.append(args)
        if state.fail:
            if args[:2] == ["git", "clone"]:
                pathlib.Path(args[-1]).mkdir()
            raise subprocess.CalledProcessError(
                returncode=1, cmd=args, stderr="unavailable"
            )
        if args[:2] == ["git", "clone"] and state.clone is not None:
            state.clone(pathlib.Path(args[-1]))
        if args[:2] == ["uv", "add"]:
            # Like `uv add --no-sync`: record the dependencies and write a lock file.
            directory = pathlib.Path(args[args.index("--directory") + 1])
            dependencies = args[args.index("--") + 1 :]
            pyproject = directory / "pyproject.toml"
            pyproject.write_text(
                pyproject.read_text(encoding="utf-8").replace(
                    "dependencies = []", f"dependencies = {json.dumps(dependencies)}"
                ),
                encoding="utf-8",
            )
            (directory / "uv.lock").write_text("lock", encoding="utf-8")
        return subprocess.CompletedProcess(args=args, returncode=0)

    def fake_urlopen(url, **_kwargs):
        state.urls.append(url)
        return io.BytesIO(state.archive)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return state


def project(directory, kind="plugin", enabled=True, extra=None):
    directory.mkdir(parents=True, exist_ok=True)
    data = {"entry_point": "entry:Extension", "enabled": enabled}
    if kind is not None:
        data["type"] = kind
    data.update(extra or {})
    (directory / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
    (directory / "entry.py").write_text(
        "raise AssertionError('Extension must not be imported')\n", encoding="utf-8"
    )
    return directory


def zip_archive(files: dict[str, str]) -> bytes:
    payload = io.BytesIO()
    with zipfile.ZipFile(payload, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return payload.getvalue()


def invoke(capsys, arguments):
    code = run(argv=["extension", *arguments, "--json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def manifest(directory) -> dict:
    return json.loads((directory / "manifest.json").read_text(encoding="utf-8"))


# --- Discovery and show ---


def test_discovery_filters_invalid_and_dependencies(extension_root, capsys):
    first = project(directory=extension_root / "plugins" / "a")
    (first / "pyproject.toml").write_text(
        '[project]\ndependencies = ["example>=1"]\n', encoding="utf-8"
    )
    # A manifest nested inside an extension, such as a test fixture, is not an extension.
    project(directory=first / "tests" / "fixture")
    broken = project(directory=extension_root / "plugins" / "broken")
    (broken / "manifest.json").write_bytes(b"\xff")
    second = project(
        directory=extension_root / "listeners" / "nested" / "b",
        kind="listener",
        enabled=False,
    )
    (second / "pyproject.toml").write_text("invalid toml [", encoding="utf-8")
    project(directory=extension_root / "plugins" / ".consortium_stage_x" / "hidden")
    project(directory=extension_root / "plugins" / "__pycache__" / "hidden")
    # A type that differs from the folder is not a problem.
    project(directory=extension_root / "agents" / "wrong", kind="plugin")
    code, envelope = invoke(capsys=capsys, arguments=["list"])
    assert code == 0 and envelope["ok"]
    assert [value["identifier"] for value in envelope["result"]] == [
        "agents/wrong",
        "listeners/nested/b",
        "plugins/a",
        "plugins/broken",
    ]
    assert envelope["result"][2]["dependencies"] == ["example>=1"]
    assert envelope["result"][0]["valid"] is True
    assert envelope["result"][0]["extension_type"] == "plugin"
    for flags, identifiers in [
        (
            ["--type", "plugin", "--state", "enabled"],
            ["agents/wrong", "plugins/a"],
        ),
        (["--state", "disabled"], ["listeners/nested/b"]),
        (["--state", "invalid"], ["plugins/broken"]),
    ]:
        code, envelope = invoke(capsys=capsys, arguments=["list", *flags])
        assert code == 0
        assert [value["identifier"] for value in envelope["result"]] == identifiers


def test_extensions_are_found_anywhere_and_take_their_kind_from_the_manifest(
    extension_root, capsys
):
    project(directory=extension_root / "mine" / "hook", kind="event-hook")
    project(directory=extension_root / "top", kind="agent")
    project(directory=extension_root / "plugins" / "mismatch", kind="listener")
    code, envelope = invoke(capsys=capsys, arguments=["list"])
    assert code == 0
    assert {
        value["identifier"]: (value["extension_type"], value["valid"])
        for value in envelope["result"]
    } == {
        "mine/hook": ("event-hook", True),
        "plugins/mismatch": ("listener", True),
        "top": ("agent", True),
    }
    code, envelope = invoke(capsys=capsys, arguments=["list", "--type", "event-hook"])
    assert [value["identifier"] for value in envelope["result"]] == ["mine/hook"]
    # Every command resolves them, by path or by short name, and tells no one off for the
    # folder.
    code, envelope = invoke(capsys=capsys, arguments=["show", "mine/hook"])
    assert (
        code == 0 and envelope["result"]["extension"]["extension_type"] == "event-hook"
    )
    assert envelope["result"]["extension"]["error"] is None
    code, _envelope = invoke(capsys=capsys, arguments=["disable", "top", "mismatch"])
    assert code == 0
    assert manifest(extension_root / "top")["enabled"] is False
    assert run(argv=["extension", "list"]) == 0
    assert "plugins/mismatch  listener  manifest: disabled" in capsys.readouterr().out
    code, _envelope = invoke(capsys=capsys, arguments=["uninstall", "hook", "--yes"])
    assert code == 0 and not (extension_root / "mine" / "hook").exists()


def test_a_manifest_without_a_known_type_is_invalid_because_the_server_will_not_load_it(
    extension_root, capsys
):
    project(directory=extension_root / "other" / "typeless", kind=None)
    project(directory=extension_root / "other" / "unknown", kind="generator")
    # An invalid manifest whose type is readable still has that kind.
    project(
        directory=extension_root / "plugins" / "extra",
        kind="plugin",
        extra={"unexpected": 1},
    )
    code, envelope = invoke(capsys=capsys, arguments=["list", "--state", "invalid"])
    assert code == 0
    by_identifier = {value["identifier"]: value for value in envelope["result"]}
    assert set(by_identifier) == {"other/typeless", "other/unknown", "plugins/extra"}
    assert by_identifier["other/typeless"]["extension_type"] is None
    assert "'type' field is required" in by_identifier["other/typeless"]["error"]
    assert "server will not load" in by_identifier["other/typeless"]["error"]
    assert by_identifier["other/unknown"]["extension_type"] is None
    assert by_identifier["other/unknown"]["valid"] is False
    assert by_identifier["plugins/extra"]["extension_type"] == "plugin"
    code, envelope = invoke(capsys=capsys, arguments=["list", "--type", "plugin"])
    assert [value["identifier"] for value in envelope["result"]] == ["plugins/extra"]
    code, envelope = invoke(capsys=capsys, arguments=["enable", "typeless"])
    assert code == 1 and not envelope["ok"]
    assert run(argv=["extension", "list"]) == 0
    assert "other/typeless  unknown  manifest: invalid" in capsys.readouterr().out


def test_a_manifest_nested_in_an_extension_is_skipped_as_the_server_skips_it(
    extension_root, capsys
):
    outer = project(directory=extension_root / "mine" / "outer")
    project(directory=outer / "fixtures" / "inner")
    code, envelope = invoke(capsys=capsys, arguments=["list"])
    assert code == 0
    assert [value["identifier"] for value in envelope["result"]] == ["mine/outer"]
    code, _envelope = invoke(capsys=capsys, arguments=["show", "inner"])
    assert code == 2


def test_static_show_and_explicit_load(extension_root, capsys):
    directory = project(directory=extension_root / "plugins" / "metadata")
    for selector in ("plugins\\metadata", "plugins/metadata/", "metadata"):
        code, envelope = invoke(capsys=capsys, arguments=["show", selector])
        assert code == 0
        assert envelope["result"]["extension"]["identifier"] == "plugins/metadata"
        assert envelope["result"]["manifest"]["type"] == "plugin"
    (directory / "sibling.py").write_text("NAME = 'Loaded'\n", encoding="utf-8")
    (directory / "entry.py").write_text(
        "from .sibling import NAME\nclass Extension:\n    name = NAME\n    label = 'test.label'\n    authors = {'A'}\n    autostart = True\n",
        encoding="utf-8",
    )
    code, envelope = invoke(capsys=capsys, arguments=["show", "metadata", "--load"])
    assert code == 0
    assert envelope["result"]["metadata"]["name"] == "Loaded"
    assert envelope["result"]["metadata"]["authors"] == ["A"]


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
def test_invalid_manifests_are_shown_as_invalid_and_never_loaded(
    extension_root, capsys, content
):
    directory = project(directory=extension_root / "plugins" / "bad")
    (directory / "manifest.json").write_bytes(content)
    code, envelope = invoke(capsys=capsys, arguments=["show", "plugins/bad"])
    assert code == 0 and envelope["result"]["extension"]["valid"] is False
    code, envelope = invoke(capsys=capsys, arguments=["show", "plugins/bad", "--load"])
    assert code == 1 and not envelope["ok"]


def test_text_output_is_readable_rather_than_json(extension_root, capsys):
    project(directory=extension_root / "plugins" / "alpha")
    for argv in (
        ["show", "plugins/alpha"],
        ["create", "plugin", "Readable", "--dry-run"],
    ):
        assert run(argv=["extension", *argv]) == 0
        out = capsys.readouterr().out
        assert "plugins/" in out
        assert not out.lstrip().startswith("{")


# --- Enable, disable and uninstall ---


def test_enable_disable_batch_idempotence_and_dry_run(extension_root, capsys):
    directory = project(directory=extension_root / "plugins" / "one", enabled=False)
    original = manifest(directory)
    project(directory=extension_root / "plugins" / "invalid", extra={"unexpected": 1})

    code, result = invoke(capsys=capsys, arguments=["enable", "one", "--dry-run"])
    assert code == 0 and result["result"]["successes"][0]["changed"]
    assert manifest(directory) == original

    # The invalid extension fails; the valid one, named twice, is enabled once.
    code, result = invoke(
        capsys=capsys, arguments=["enable", "one", "plugins/one", "invalid"]
    )
    assert code == 1 and len(result["result"]["successes"]) == 1
    assert len(result["errors"]) == 1
    # Only the flag changes, and the rewrite leaves no temporary file behind.
    assert manifest(directory) == {**original, "enabled": True}
    assert (directory / "manifest.json").read_bytes().endswith(b"\n")
    assert [path.name for path in directory.iterdir()] == ["entry.py", "manifest.json"]

    code, result = invoke(capsys=capsys, arguments=["enable", "one"])
    assert code == 0 and not result["result"]["successes"][0]["changed"]
    for changed in (True, False):
        code, result = invoke(capsys=capsys, arguments=["disable", "one"])
        assert code == 0 and result["result"]["successes"][0]["changed"] is changed
    assert manifest(directory) == original

    (directory / "manifest.json").write_text("[]", encoding="utf-8")
    code, result = invoke(capsys=capsys, arguments=["enable", "one"])
    assert code != 0 and not result["ok"]


def test_resolution_errors_precede_any_mutation(extension_root, capsys):
    first = project(directory=extension_root / "plugins" / "same", enabled=False)
    project(directory=extension_root / "listeners" / "same", kind="listener")
    for selector in ("same", "missing"):
        code, result = invoke(
            capsys=capsys, arguments=["enable", "plugins/same", selector]
        )
        assert code == 2 and not result["ok"]
        if selector == "same":
            assert "plugins/same" in result["errors"][0]["message"]
            assert "listeners/same" in result["errors"][0]["message"]
    assert not manifest(first)["enabled"]


def test_uninstall_confirmation_invalid_dry_run_and_partial_failure(
    extension_root, capsys, monkeypatch
):
    first = project(directory=extension_root / "plugins" / "one")
    second = project(directory=extension_root / "plugins" / "broken")
    (second / "manifest.json").write_text("broken", encoding="utf-8")
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one"])
    assert code == 2 and first.exists()
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one", "--dry-run"])
    assert code == 0 and first.exists()

    # There is no portable way to make a directory undeletable, so removal is made to
    # fail for one of the two.
    from consortium.cli.operations import extensions

    original = extensions.rmtree_clearing_readonly

    def remove(path):
        if path == second:
            raise PermissionError("locked")
        original(path=path)

    with monkeypatch.context() as patch:
        patch.setattr(extensions, "rmtree_clearing_readonly", remove)
        code, result = invoke(
            capsys=capsys, arguments=["uninstall", "one", "broken", "--yes"]
        )
    assert code == 1 and len(result["errors"]) == 1
    assert not first.exists() and second.exists()
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "broken", "--yes"])
    assert code == 0 and not second.exists()


def test_uninstall_removes_readonly_files(extension_root, capsys):
    directory = project(directory=extension_root / "plugins" / "ro_comp")
    ro_file = directory / "locked.txt"
    ro_file.write_text("locked", encoding="utf-8")
    ro_file.chmod(stat.S_IREAD)
    code, result = invoke(capsys=capsys, arguments=["uninstall", "ro_comp", "--yes"])
    assert code == 0 and result["ok"]
    assert not directory.exists()


# --- Create ---


@pytest.mark.parametrize("kind", ["plugin", "event-hook", "listener", "agent"])
def test_create_safe_templates_all_types(extension_root, capsys, kind):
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
            "tests.created-label_1",
            "--author",
            'Author " \\ \n',
        ],
    )
    assert code == 0 and result["ok"]
    directory = pathlib.Path(result["result"]["destination"])
    model = ExtensionManifestModel.model_validate_json(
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
    release = json.loads(PathsService().release_json_file.read_text(encoding="utf-8"))
    assert ast.literal_eval(assignments["name"]) == name
    assert ast.literal_eval(assignments["label"]) == "tests.created-label_1"
    assert ast.literal_eval(assignments["description"]) == 'Text " \\ \n %%NAME%%'
    assert ast.literal_eval(assignments["authors"]) == {'Author " \\ \n'}
    assert (
        ast.literal_eval(assignments["compatible_framework_version"])
        == f">={release['version']}"
    )
    code, load_result = invoke(
        capsys=capsys, arguments=["show", result["result"]["identifier"], "--load"]
    )
    assert code == 0 and load_result["ok"]
    assert load_result["result"]["metadata"]["name"] == name
    code, _result = invoke(capsys=capsys, arguments=["create", kind, name])
    assert code == 1


@pytest.mark.parametrize(
    "arguments",
    [
        ["--label", 'Label"\\\n'],
        ["--label=-leading.dash"],
        ["--label", "spaced label"],
        # Without --label, the label comes from the name, here with a non-ASCII letter.
        [],
    ],
    ids=["quoted", "leading-dash", "space", "derived-non-ascii"],
)
def test_create_refuses_an_invalid_label(extension_root, capsys, arguments):
    code, result = invoke(
        capsys=capsys, arguments=["create", "plugin", "caf\u00e9", *arguments]
    )

    assert code == 2 and result["ok"] is False
    assert "Invalid extension label" in result["errors"][0]["message"]
    assert not (extension_root / "plugins").exists() or not any(
        (extension_root / "plugins").iterdir()
    )


def test_create_specific_options(extension_root, capsys):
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


def test_create_adds_dependencies_with_uv_before_placing(
    extension_root, capsys, remote
):
    argv = ["create", "plugin", "Test Name", "--dependency", "example>=1"]
    code, _result = invoke(capsys=capsys, arguments=[*argv, "--dry-run"])
    assert code == 0 and not extension_root.exists()
    assert remote.commands == []

    code, result = invoke(capsys=capsys, arguments=argv)
    assert code == 0
    destination = pathlib.Path(result["result"]["destination"])
    [command] = remote.commands
    assert command[:2] == ["uv", "add"] and "example>=1" in command
    # uv runs in a staging directory, and its standalone lock file is not kept.
    assert str(destination) not in command
    assert "example>=1" in (destination / "pyproject.toml").read_text(encoding="utf-8")
    assert not (destination / "uv.lock").exists()

    remote.fail = True
    code, _result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Failed Dep", "--dependency", "bad-pkg"],
    )
    assert code == 1
    assert not (extension_root / "plugins" / "failed_dep").exists()
    assert not list(extension_root.rglob(".consortium_stage_*"))


def test_create_goes_to_the_category_folder_by_default(extension_root, capsys):
    code, result = invoke(capsys=capsys, arguments=["create", "event-hook", "Hook One"])
    assert code == 0
    assert result["result"]["identifier"] == "event_hooks/hook_one"
    assert result["result"]["outside_category"] is False
    assert manifest(extension_root / "event_hooks" / "hook_one")["type"] == "event-hook"
    assert run(argv=["extension", "create", "plugin", "Plain", "--dry-run"]) == 0
    assert "Note:" not in capsys.readouterr().out


@pytest.mark.parametrize(
    ("destination", "identifier", "outside"),
    [
        ("mine/custom", "mine/custom", True),
        ("plugins/grouped/custom", "plugins/grouped/custom", False),
        ("plugins/custom", "plugins/custom", False),
        ("plugins/../mine/custom", "mine/custom", True),
        # An absolute path inside the extensions directory.
        ("<absolute>", "mine/custom", True),
    ],
)
def test_create_destination_override_inside_the_extensions_directory(
    extension_root, capsys, destination, identifier, outside
):
    if destination == "<absolute>":
        destination = str(extension_root / "mine" / "custom")
    code, result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Custom", "--destination", destination],
    )
    assert code == 0 and result["ok"]
    assert result["result"]["identifier"] == identifier
    assert result["result"]["outside_category"] is outside
    assert manifest(extension_root / identifier)["type"] == "plugin"
    # It is discovered, with its kind, wherever it was put.
    code, listed = invoke(capsys=capsys, arguments=["list"])
    assert [
        (v["identifier"], v["extension_type"], v["valid"]) for v in listed["result"]
    ] == [(identifier, "plugin", True)]


def test_create_destination_note_is_printed_only_outside_the_category_folder(
    extension_root, capsys
):
    assert (
        run(argv=["extension", "create", "plugin", "A", "--destination", "mine/a"]) == 0
    )
    out = capsys.readouterr().out
    assert "Note: mine/a is outside the plugins/ folder" in out
    assert "folders are a convention" in out
    assert (
        run(argv=["extension", "create", "plugin", "B", "--destination", "plugins/b"])
        == 0
    )
    assert "Note:" not in capsys.readouterr().out
    assert (
        run(
            argv=[
                "extension",
                "create",
                "plugin",
                "C",
                "--destination",
                "mine/c",
                "--dry-run",
            ]
        )
        == 0
    )
    assert "Note: mine/c is outside" in capsys.readouterr().out
    assert not (extension_root / "mine" / "c").exists()


@pytest.mark.parametrize(
    "destination",
    [
        "..",
        "../escape",
        "plugins/../../escape",
        ".",
        "plugins/not-an-identifier",
        "plugins/.hidden",
        "plugins/__pycache__/cached",
        "plugins/existing_extension/inside",
        "<outside>",
    ],
)
def test_create_destination_override_refuses_unusable_paths(
    extension_root, capsys, tmp_path, destination
):
    project(directory=extension_root / "plugins" / "existing_extension")
    if destination == "<outside>":
        destination = str(tmp_path / "elsewhere")
    code, result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Custom", "--destination", destination],
    )
    assert code == 2 and result["ok"] is False
    assert [path.name for path in extension_root.iterdir()] == ["plugins"]
    assert [path.name for path in (extension_root / "plugins").iterdir()] == [
        "existing_extension"
    ]
    assert not (tmp_path / "elsewhere").exists() and not (tmp_path / "escape").exists()


# An extension placed at the category folder itself makes the default destination of
# every later one of that kind a folder inside it, which discovery would never reach.
def test_create_default_destination_inside_an_extension_is_refused(
    extension_root, capsys
):
    assert (
        run(argv=["extension", "create", "plugin", "Outer", "--destination", "plugins"])
        == 0
    )
    capsys.readouterr()
    code, result = invoke(capsys=capsys, arguments=["create", "plugin", "Inner"])
    assert code == 2 and result["ok"] is False
    assert "inside the extension plugins" in result["errors"][0]["message"]
    assert not (extension_root / "plugins" / "inner").exists()


def test_create_destination_override_refuses_an_existing_destination(
    extension_root, capsys
):
    project(directory=extension_root / "mine" / "taken")
    code, result = invoke(
        capsys=capsys,
        arguments=["create", "plugin", "Taken", "--destination", "mine/taken"],
    )
    assert code == 1 and result["ok"] is False
    assert [path.name for path in (extension_root / "mine" / "taken").iterdir()] == [
        "entry.py",
        "manifest.json",
    ]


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
def test_usage_json_errors(extension_root, capsys, arguments):
    code, result = invoke(capsys=capsys, arguments=arguments)
    assert code == 2 and result["ok"] is False and result["errors"]
    assert not extension_root.exists()


# --- Install from a local directory ---


def test_install_local_single_collision_rename_and_dry_run(
    extension_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "source")
    (source / ".git").mkdir()
    (source / ".git" / "ignored").write_text("ignored", encoding="utf-8")
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--name", "renamed", "--dry-run"],
    )
    assert code == 0 and not extension_root.exists()
    assert result["result"]["plan"][0]["identifier"] == "plugins/renamed"
    code, _result = invoke(
        capsys=capsys, arguments=["install", str(source), "--name", "renamed"]
    )
    assert code == 0
    destination = extension_root / "plugins" / "renamed"
    assert (destination / "manifest.json").exists()
    assert not (destination / ".git").exists()
    code, _result = invoke(
        capsys=capsys, arguments=["install", str(source), "--name", "renamed"]
    )
    assert code == 1
    assert not list(extension_root.rglob(".consortium_stage_*"))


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
def test_install_rejects_unsafe_destination_names(
    extension_root, tmp_path, capsys, name
):
    source = project(directory=tmp_path / "source")
    code, result = invoke(
        capsys=capsys, arguments=["install", str(source), "--name", name]
    )
    assert code == 2 and not result["ok"]
    assert not extension_root.exists()


def test_install_rejects_sources_without_extensions(extension_root, tmp_path, capsys):
    empty = tmp_path / "empty"
    empty.mkdir()
    for source in (empty, tmp_path / "no_such_dir"):
        code, result = invoke(capsys=capsys, arguments=["install", str(source)])
        assert code == 2 and not result["ok"]
    assert not extension_root.exists()


def test_install_selection_and_preflight(extension_root, tmp_path, capsys):
    source = tmp_path / "source"
    project(directory=source / "a")
    project(directory=source / "b", kind="event-hook")
    for flags in (
        [],
        ["--select", "missing"],
        ["--all", "--name", "one"],
        ["--select", "a", "--all"],
    ):
        code, result = invoke(capsys=capsys, arguments=["install", str(source), *flags])
        assert code == 2 and not result["ok"]
    assert not extension_root.exists()

    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--select", "a", "--select", "a"],
    )
    assert code == 0 and len(result["result"]["successes"]) == 1
    # One collision fails the whole batch before anything else is placed.
    code, _result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 1
    assert not (extension_root / "event_hooks" / "b").exists()

    shutil.rmtree(extension_root / "plugins" / "a")
    code, result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 0 and len(result["result"]["successes"]) == 2
    assert (extension_root / "plugins" / "a" / "manifest.json").exists()
    assert (extension_root / "event_hooks" / "b" / "manifest.json").exists()


_OMIT = "<omit>"


@pytest.mark.parametrize(
    ("declared", "supplied", "invalid", "allow", "exit_code"),
    [
        ("plugin", None, False, False, 0),
        (_OMIT, "agent", False, False, 0),
        (_OMIT, None, False, False, 2),
        ("plugin", "plugin", False, False, 0),
        ("plugin", "agent", False, False, 2),
        ("plugin", "agent", True, True, 2),
        ("plugin", None, True, True, 0),
        (_OMIT, "listener", True, True, 0),
        (_OMIT, None, True, True, 2),
        ("plugin", None, True, False, 1),
        # A declared type that is not a type is never overridden.
        (None, "plugin", False, True, 2),
        ([], "plugin", False, True, 2),
        ({}, "plugin", False, True, 2),
        ("unknown", "plugin", False, True, 2),
    ],
)
def test_install_type_resolution_matrix(
    extension_root, tmp_path, capsys, declared, supplied, invalid, allow, exit_code
):
    extra = {} if declared is _OMIT else {"type": declared}
    if invalid:
        extra["unexpected"] = 1
    source = project(directory=tmp_path / "source", kind=None, extra=extra)
    flags = ["--type", supplied] if supplied else []
    if allow:
        flags.append("--allow-invalid")
    code, result = invoke(capsys=capsys, arguments=["install", str(source), *flags])
    assert code == exit_code
    assert result["ok"] is (exit_code == 0)
    if exit_code != 0:
        assert not extension_root.exists()


def test_install_without_a_type_writes_the_type_it_is_given(
    extension_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "source", kind=None)
    original = manifest(source)
    assert "type" not in original
    # Neither the manifest nor `--type` says the kind: the server needs one.
    code, result = invoke(capsys=capsys, arguments=["install", str(source)])
    assert code == 2 and not result["ok"] and "--type" in result["errors"][0]["message"]
    assert not extension_root.exists()

    code, result = invoke(
        capsys=capsys, arguments=["install", str(source), "--type", "listener"]
    )
    assert code == 0 and result["ok"]
    installed = extension_root / "listeners" / "source"
    assert manifest(installed) == {**original, "type": "listener"}
    assert (installed / "manifest.json").read_bytes().endswith(b"\n")
    # The source is left as it was, and the copy is a valid extension of that kind.
    assert manifest(source) == original
    code, listed = invoke(capsys=capsys, arguments=["list"])
    assert [
        (v["identifier"], v["extension_type"], v["valid"]) for v in listed["result"]
    ] == [("listeners/source", "listener", True)]


def test_install_dry_run_reports_that_it_would_write_the_type(
    extension_root, tmp_path, capsys
):
    typed = project(directory=tmp_path / "typed")
    untyped = project(directory=tmp_path / "untyped", kind=None)
    original = manifest(untyped)
    for source, writes in ((typed, False), (untyped, True)):
        code, result = invoke(
            capsys=capsys,
            arguments=["install", str(source), "--type", "plugin", "--dry-run"],
        )
        assert code == 0
        assert result["result"]["plan"][0]["write_type"] is writes
    assert manifest(untyped) == original and not extension_root.exists()


def test_install_writes_the_type_into_an_invalid_manifest_only_when_allowed(
    extension_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "source", kind=None, extra={"unexpected": 1})
    code, _result = invoke(
        capsys=capsys, arguments=["install", str(source), "--type", "agent"]
    )
    assert code == 1 and not extension_root.exists()
    code, _result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--type", "agent", "--allow-invalid"],
    )
    assert code == 0
    assert manifest(extension_root / "agents" / "source")["type"] == "agent"
    # A manifest that cannot be read cannot be given a type.
    broken = project(directory=tmp_path / "broken", kind=None)
    (broken / "manifest.json").write_text("not json", encoding="utf-8")
    code, _result = invoke(
        capsys=capsys,
        arguments=["install", str(broken), "--type", "agent", "--allow-invalid"],
    )
    assert code == 1 and not (extension_root / "agents" / "broken").exists()


def test_install_goes_to_the_category_folder_by_default(
    extension_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "source", kind="event-hook")
    code, result = invoke(capsys=capsys, arguments=["install", str(source)])
    assert code == 0
    assert result["result"]["plan"][0]["identifier"] == "event_hooks/source"
    assert result["result"]["plan"][0]["outside_category"] is False
    assert manifest(extension_root / "event_hooks" / "source")["type"] == "event-hook"


def test_install_destination_override(extension_root, tmp_path, capsys):
    source = project(directory=tmp_path / "source", kind=None)
    assert (
        run(
            argv=[
                "extension",
                "install",
                str(source),
                "--type",
                "plugin",
                "--destination",
                "mine/installed",
            ]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert "Installed mine/installed." in out
    assert "Note: mine/installed is outside the plugins/ folder" in out
    assert manifest(extension_root / "mine" / "installed")["type"] == "plugin"
    code, listed = invoke(capsys=capsys, arguments=["list"])
    assert [(v["identifier"], v["extension_type"]) for v in listed["result"]] == [
        ("mine/installed", "plugin")
    ]
    # Inside the category folder there is nothing to note.
    typed = project(directory=tmp_path / "typed")
    assert (
        run(
            argv=[
                "extension",
                "install",
                str(typed),
                "--destination",
                "plugins/group/typed",
            ]
        )
        == 0
    )
    assert "Note:" not in capsys.readouterr().out


# With an override the source folder's name is not used, so it need not be a package name.
def test_install_destination_override_ignores_the_source_folder_name(
    extension_root, tmp_path, capsys
):
    source = project(directory=tmp_path / "my-plugin")
    assert (
        run(argv=["extension", "install", str(source), "--destination", "mine/custom"])
        == 0
    )
    assert (extension_root / "mine" / "custom" / "manifest.json").exists()


@pytest.mark.parametrize(
    "flags",
    [
        ["--destination", "../escape"],
        ["--destination", "<outside>"],
        ["--destination", "plugins/bad-name"],
        ["--destination", "mine/x", "--name", "y"],
    ],
)
def test_install_destination_override_refuses_unusable_paths(
    extension_root, tmp_path, capsys, flags
):
    source = project(directory=tmp_path / "source")
    flags = [str(tmp_path / "elsewhere") if f == "<outside>" else f for f in flags]
    code, result = invoke(capsys=capsys, arguments=["install", str(source), *flags])
    assert code == 2 and result["ok"] is False
    assert not extension_root.exists()
    assert not (tmp_path / "elsewhere").exists() and not (tmp_path / "escape").exists()


def test_install_destination_override_needs_a_single_extension_and_a_free_path(
    extension_root, tmp_path, capsys
):
    source = tmp_path / "source"
    project(directory=source / "a")
    project(directory=source / "b")
    code, _result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--all", "--destination", "mine/x"],
    )
    assert code == 2 and not extension_root.exists()
    project(directory=extension_root / "mine" / "taken")
    code, _result = invoke(
        capsys=capsys,
        arguments=[
            "install",
            str(source),
            "--select",
            "a",
            "--destination",
            "mine/taken",
        ],
    )
    assert code == 1


def test_install_batch_failure_preserves_success_and_cleans_staging(
    extension_root, tmp_path, capsys, monkeypatch
):
    source = tmp_path / "source"
    project(directory=source / "a")
    project(directory=source / "b")
    # A copy that fails partway, as a full disk would.
    original = shutil.copytree

    def copy(src, dst, **kwargs):
        if pathlib.Path(src).name == "b":
            (pathlib.Path(dst) / "partial").write_text("partial", encoding="utf-8")
            raise OSError("copy failed")
        return original(src, dst, **kwargs)

    monkeypatch.setattr(shutil, "copytree", copy)
    code, result = invoke(capsys=capsys, arguments=["install", str(source), "--all"])
    assert code == 1 and len(result["errors"]) == 1
    assert (extension_root / "plugins" / "a" / "manifest.json").exists()
    assert not (extension_root / "plugins" / "b").exists()
    assert not list(extension_root.rglob(".consortium_stage_*"))


def test_staging_rechecks_the_destination_before_placing(tmp_path):
    # The destination appearing between the plan and the move is a race no command can
    # provoke on demand, so the staging helper is called directly.
    destination = tmp_path / "destination"

    def populate(staged):
        (staged / "file").write_text("staged", encoding="utf-8")
        destination.mkdir()
        (destination / "file").write_text("raced", encoding="utf-8")

    with pytest.raises(CLIOperationError):
        installation.stage_and_place_directory(
            staging_parent=tmp_path, populate=populate, destination=destination
        )
    assert (destination / "file").read_text(encoding="utf-8") == "raced"
    assert not list(tmp_path.glob(".consortium_stage_*"))


# --- Install from git and archives ---


@pytest.mark.parametrize(
    ("source", "kind", "name"),
    [
        ("git@example.test:repo", "git", None),
        ("ssh://example.test/repo", "git", None),
        ("https://example.test/my-cool-plugin.git", "git", "my_cool_plugin"),
        ("https://example.test/my-archive.tar.xz?download=1", "archive", "my_archive"),
        ("https://example.test/my-archive.zip", "archive", "my_archive"),
    ],
)
@pytest.mark.parametrize("root_manifest", [False, True])
def test_remote_sources_are_acquired_by_kind_and_cleaned_up(
    extension_root,
    acquisition_directory,
    capsys,
    remote,
    source,
    kind,
    name,
    root_manifest,
):
    # An extension at the source's root is named after the source.
    folder = "" if root_manifest else "repo/remote_extension/"
    remote.clone = lambda directory: project(
        directory=directory / folder.removeprefix("repo/")
    )
    remote.archive = zip_archive(
        {f"{folder}manifest.json": json.dumps(PLUGIN_MANIFEST)}
    )

    code, result = invoke(capsys=capsys, arguments=["install", source, "--dry-run"])

    assert code == 0 and result["ok"]
    assert bool(remote.urls) is (kind == "archive")
    assert any(c[:2] == ["git", "clone"] for c in remote.commands) is (kind == "git")
    [planned] = result["result"]["plan"]
    if not root_manifest:
        assert planned["identifier"] == "plugins/remote_extension"
    elif name is not None:
        assert planned["identifier"] == f"plugins/{name}"
    assert not extension_root.exists()
    assert not list(acquisition_directory.iterdir())


def test_git_install_checks_out_the_requested_ref(
    extension_root, acquisition_directory, capsys, remote
):
    remote.clone = lambda directory: project(directory=directory / "git_extension")
    code, result = invoke(
        capsys=capsys,
        arguments=["install", "https://example.test/repo.git", "--ref", "abc123"],
    )
    assert code == 0 and result["ok"]
    assert (extension_root / "plugins" / "git_extension" / "manifest.json").exists()
    assert any("abc123" in command for command in remote.commands[1:])
    assert not list(acquisition_directory.iterdir())


def test_ambiguous_remote_source_needs_a_source_kind(extension_root, capsys, remote):
    code, result = invoke(
        capsys=capsys, arguments=["install", "https://example.test/repository"]
    )
    assert code == 2
    assert "--source-kind" in result["errors"][0]["message"]
    assert remote.commands == [] and remote.urls == []


def _tar_archive(member: tarfile.TarInfo, content: bytes | None) -> bytes:
    payload = io.BytesIO()
    with tarfile.open(fileobj=payload, mode="w") as archive:
        archive.addfile(
            tarinfo=member, fileobj=None if content is None else io.BytesIO(content)
        )
    return payload.getvalue()


def _traversal_archive(name: str, archive_kind: str) -> bytes:
    if archive_kind == "zip":
        return zip_archive({name: "bad"})
    member = tarfile.TarInfo(name=name)
    member.size = 3
    return _tar_archive(member=member, content=b"bad")


def _link_archive(link_kind: str) -> bytes:
    if link_kind == "zip":
        payload = io.BytesIO()
        with zipfile.ZipFile(payload, "w") as archive:
            member = zipfile.ZipInfo("link")
            member.create_system = 3
            member.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(member, "../../escape")
        return payload.getvalue()
    member = tarfile.TarInfo(name="link")
    member.type = tarfile.SYMTYPE if link_kind == "tar-symlink" else tarfile.LNKTYPE
    member.linkname = "../../escape"
    return _tar_archive(member=member, content=None)


@pytest.mark.parametrize(
    "archive",
    [
        pytest.param(_traversal_archive(name, kind), id=f"{kind}:{name}")
        for kind in ("zip", "tar")
        for name in (
            "../escape",
            "/absolute",
            "C:/drive",
            "..\\escape",
            "safe/../../escape",
        )
    ]
    + [
        pytest.param(_link_archive(kind), id=kind)
        for kind in ("zip", "tar-symlink", "tar-hardlink")
    ],
)
def test_archives_with_escaping_paths_or_links_are_rejected(
    extension_root, acquisition_directory, capsys, remote, archive
):
    remote.archive = archive
    code, result = invoke(
        capsys=capsys, arguments=["install", "https://example.test/extensions.zip"]
    )
    assert code == 1 and not result["ok"]
    assert not list(acquisition_directory.parent.rglob("escape"))
    assert not list(acquisition_directory.iterdir())
    assert not extension_root.exists()


def test_failed_clone_is_cleaned_up(
    extension_root, acquisition_directory, capsys, remote
):
    remote.fail = True
    code, result = invoke(capsys=capsys, arguments=["install", "git@example.test:repo"])
    assert code == 1 and not result["ok"]
    assert not list(acquisition_directory.iterdir())
    assert not extension_root.exists()


# --- Interactive create, install and uninstall ---


def test_interactive_create_and_uninstall_cancellation(
    extension_root, capsys, monkeypatch
):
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
    assert code == 130 and not extension_root.exists()
    directory = project(directory=extension_root / "plugins" / "one")
    monkeypatch.setattr(widgets, "confirm", Mock(return_value=False))
    code, _result = invoke(capsys=capsys, arguments=["uninstall", "one"])
    assert code == 130 and directory.exists()
    assert "plugins/one" in widgets.confirm.call_args.kwargs["message"]


def test_interactive_create_confirms_before_writing(
    extension_root, capsys, monkeypatch
):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)

    def confirm(message, default, danger):
        assert not extension_root.exists()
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
    assert (extension_root / "plugins" / "interactive" / "manifest.json").exists()


def test_interactive_install_plan_confirmation_and_missing_type(
    extension_root, tmp_path, capsys, monkeypatch
):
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
    assert not extension_root.exists()
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value="renamed"))
    confirmation.return_value = True
    code, result = invoke(
        capsys=capsys,
        arguments=["install", str(source), "--select", "one", "--interactive"],
    )
    assert code == 0 and result["ok"]
    assert (extension_root / "listeners" / "renamed" / "manifest.json").exists()
