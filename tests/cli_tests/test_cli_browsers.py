import json
import pathlib
import shutil
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from consortium.cli.commands import repo
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.operations import (
    components,
    installation,
    repositories,
    scaffolding,
)
from consortium.cli.ui import component_browser, repo_browser, widgets
from consortium.server.services.paths_service import PathsService


@pytest.fixture
def ui(monkeypatch):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: True)
    confirmation = Mock(return_value=True)
    monkeypatch.setattr(widgets, "confirm", confirmation)
    return confirmation


@pytest.fixture
def component_environment(tmp_path, monkeypatch):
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
        Mock(
            side_effect=AssertionError("Component browsing initialized server services")
        ),
    )
    with CLIContext() as context:
        yield SimpleNamespace(context=context, directory=directory)


def _project(directory: pathlib.Path, enabled: bool = True) -> pathlib.Path:
    directory.mkdir(parents=True)
    manifest = directory / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "type": "plugin",
                "entry_point": "entry:Component",
                "enabled": enabled,
            }
        ),
        encoding="utf-8",
    )
    (directory / "entry.py").write_text(
        "class Component:\n    name = 'Loaded browser metadata'\n", encoding="utf-8"
    )
    return manifest


@pytest.fixture
def repository_environment(tmp_path, monkeypatch):
    context = CLIContext(server_data_directory=tmp_path / "server-data")
    monkeypatch.setattr(repo, "CLIContext", lambda **_kwargs: context)
    try:
        yield context
    finally:
        context.close()


@pytest.fixture
def seeded_repository(repository_environment):
    service = repository_environment.get_server_services().assets_repository_service
    root = service.repository_directory_path
    root.mkdir(parents=True, exist_ok=True)
    resource = service.create_file(
        content=b"hello",
        name="report.txt",
        description="Browser description",
        data={"user_account": None, "domain": "example"},
    )
    missing = service.create_file(content=b"missing", name="missing.txt")
    missing.path.unlink()
    (root / "loose file.txt").write_text("untracked", encoding="utf-8")
    return SimpleNamespace(
        context=repository_environment,
        service=service,
        root=root,
        key="id:" + str(resource.resource_id),
        resource=resource,
        missing_key="id:" + str(missing.resource_id),
    )


def _menus(monkeypatch, events, choices):
    browser = Mock(side_effect=events)
    menu = Mock(side_effect=choices)
    monkeypatch.setattr(widgets, "run_list_browser", browser)
    monkeypatch.setattr(widgets, "select_one", menu)
    return browser, menu


@pytest.mark.parametrize(
    "argv",
    [
        ["component"],
        ["component", "browse"],
        ["repo"],
        ["repo", "browse"],
        ["repo", "browse", "assets"],
    ],
)
def test_non_tty_rejection_before_any_services(argv, monkeypatch, capsys):
    monkeypatch.setattr(widgets, "is_interactive_tty", lambda: False)
    monkeypatch.setattr(
        CLIContext, "get_server_services", Mock(side_effect=AssertionError)
    )
    monkeypatch.setattr(
        CLIContext, "paths_service", property(Mock(side_effect=AssertionError))
    )
    assert run(argv=argv) == 2
    error = capsys.readouterr().err
    assert "terminal" in error
    assert f"consortium {argv[0]} list" in error


@pytest.mark.parametrize(
    "argv, category",
    [
        (["component"], None),
        (["component", "browse", "--type", "plugin"], "plugin"),
    ],
)
def test_component_launch_state_and_fresh_manifests(
    component_environment, ui, monkeypatch, argv, category
):
    manifest = _project(directory=component_environment.directory / "plugins" / "one")
    states = []

    def browse(message, items, state):
        states.append(state)
        assert state.category == category
        if len(states) == 1:
            assert "[enabled]" in items[0].label
            state.search = "one"
            state.selected_ids.add("plugins/one")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            manifest.write_text(
                json.dumps({**data, "enabled": False}), encoding="utf-8"
            )
            return "refresh", "plugins/one"
        assert state.search == "one"
        assert state.selected_ids == {"plugins/one"}
        assert "[disabled]" in items[0].label
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    assert run(argv=argv) == 0
    assert len(states) == 2 and states[0] is states[1]


@pytest.mark.parametrize("action", ["enable", "disable", "load", "uninstall"])
def test_component_details_real_operations(
    component_environment, ui, monkeypatch, capsys, action
):
    manifest = _project(
        directory=component_environment.directory / "plugins" / "one",
        enabled=action != "enable",
    )
    operation_name = {
        "enable": "set_components_enabled",
        "disable": "set_components_enabled",
        "load": "load_component_metadata",
        "uninstall": "uninstall_components",
    }[action]
    operation = Mock(wraps=getattr(components, operation_name))
    monkeypatch.setattr(components, operation_name, operation)
    browser, _menu = _menus(
        monkeypatch=monkeypatch,
        events=[("open", "plugins/one"), ("back", None)],
        choices=[action],
    )
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    operation.assert_called_once()
    output = capsys.readouterr().out
    for label in (
        "Identifier:",
        "Type:",
        "Manifest enabled:",
        "Entry point:",
        "Location:",
        "Dependencies:",
    ):
        assert label in output
    if action == "load":
        assert "Loaded browser metadata" in output
    else:
        assert f"Tip: consortium component {action} plugins/one" in output
        if action == "uninstall":
            assert not manifest.exists()
            ui.assert_called_once_with(
                message="Uninstall plugins/one?", default=False, danger=True
            )
            assert "--yes" in output
        else:
            assert json.loads(manifest.read_text(encoding="utf-8"))["enabled"] is (
                action == "enable"
            )
            assert "in its manifest" in output
    assert (
        browser.call_args_list[0].kwargs["state"]
        is browser.call_args_list[1].kwargs["state"]
    )


@pytest.mark.parametrize("action", ["enable", "disable", "uninstall"])
def test_component_selected_batch(
    component_environment, ui, monkeypatch, capsys, action
):
    for name in ("one", "two"):
        _project(
            directory=component_environment.directory / "plugins" / name,
            enabled=action != "enable",
        )
    calls = 0

    def browse(message, items, state):
        nonlocal calls
        calls += 1
        if calls == 1:
            state.selected_ids.update({"plugins/two", "plugins/one"})
            return "actions", None
        assert all(item.category == "plugin" for item in items)
        if action == "uninstall":
            assert items == []
        else:
            assert all(f"[{action}d]" in item.label for item in items)
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value=action))
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert (
        f"Tip: consortium component {action} plugins/one plugins/two"
        in capsys.readouterr().out
    )
    if action == "uninstall":
        ui.assert_called_once_with(
            message="Uninstall plugins/one, plugins/two?", default=False, danger=True
        )


@pytest.mark.parametrize("event", ["open", "actions"])
def test_component_disappearing_target(
    component_environment, ui, monkeypatch, capsys, event
):
    manifest = _project(directory=component_environment.directory / "plugins" / "gone")
    calls = 0

    def browse(message, items, state):
        nonlocal calls
        calls += 1
        if calls == 1:
            shutil.rmtree(path=manifest.parent)
            return event, "plugins/gone"
        assert items == []
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="enable"))
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert "gone" in capsys.readouterr().err


def test_invalid_component_details(component_environment, ui, monkeypatch, capsys):
    manifest = _project(
        directory=component_environment.directory / "plugins" / "broken"
    )
    manifest.write_text("invalid", encoding="utf-8")
    browser, menu = _menus(
        monkeypatch=monkeypatch,
        events=[("open", "plugins/broken"), ("back", None)],
        choices=["back"],
    )
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert "[invalid]" in browser.call_args_list[0].kwargs["items"][0].label
    assert menu.call_args.kwargs["options"] == [
        ("uninstall", "Uninstall"),
        ("back", "Back"),
    ]
    assert "Validation error:" in capsys.readouterr().out


@pytest.mark.parametrize("action", ["create", "install"])
def test_component_wizards_reuse_real_operations(
    component_environment, tmp_path, ui, monkeypatch, capsys, action
):
    if action == "create":
        operation = Mock(wraps=scaffolding.create_component)
        monkeypatch.setattr(scaffolding, "create_component", operation)
        choices = ["create", "plugin"]
        answers = ["created", "Label", "Description", "0.2.0", ">=0.1.0a1", "", ""]
        expected = "created"
    else:
        source = _project(directory=tmp_path / "source").parent
        operation = Mock(wraps=installation.place_installations)
        monkeypatch.setattr(installation, "place_installations", operation)
        choices = ["install"]
        answers = [str(source), "installed"]
        expected = "installed"
    _menus(
        monkeypatch=monkeypatch,
        events=[("actions", None), ("back", None)],
        choices=choices,
    )
    monkeypatch.setattr(widgets, "prompt_text", Mock(side_effect=answers))
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert operation.called
    assert (
        component_environment.directory / "plugins" / expected / "manifest.json"
    ).exists()
    output = capsys.readouterr().out
    assert f"Tip: consortium component {action}" in output
    assert expected in output


@pytest.mark.parametrize("event, expected", [("cancel", 130), ("back", 0)])
def test_component_exit(component_environment, ui, monkeypatch, event, expected):
    _menus(monkeypatch=monkeypatch, events=[(event, None)], choices=[])
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == expected
    )


def test_component_browser_handles_discovery_error_and_ignores_hidden_selections(
    component_environment, ui, monkeypatch, capsys
):
    from consortium.cli.output import CLIOperationError

    with monkeypatch.context() as patch:
        patch.setattr(
            components,
            "discover_components",
            Mock(side_effect=CLIOperationError("Permission denied")),
        )
        assert (
            component_browser.run_component_browser(
                context=component_environment.context
            )
            == 1
        )
    assert "Permission denied" in capsys.readouterr().err

    _project(directory=component_environment.directory / "plugins" / "hidden_p")
    listener_dir = component_environment.directory / "listeners" / "visible_l"
    listener_dir.mkdir(parents=True)
    (listener_dir / "manifest.json").write_text(
        json.dumps(
            {
                "type": "listener",
                "entry_point": "entry:Component",
                "enabled": True,
            }
        ),
        encoding="utf-8",
    )
    events = iter([("actions", "listeners/visible_l"), ("back", None)])

    def fake_browser(message, items, state):
        action, cursor_id = next(events)
        if action == "actions":
            state.selected_ids.add("plugins/hidden_p")
            state.category = "listener"
            state.reconcile(items=items)
        return action, cursor_id

    monkeypatch.setattr(widgets, "run_list_browser", fake_browser)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="disable"))
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert (
        json.loads(
            (
                component_environment.directory
                / "plugins"
                / "hidden_p"
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )["enabled"]
        is True
    )
    assert (
        json.loads(
            (
                component_environment.directory
                / "listeners"
                / "visible_l"
                / "manifest.json"
            ).read_text(encoding="utf-8")
        )["enabled"]
        is False
    )


def test_repo_browser_actions_skips_checksum(seeded_repository, ui, monkeypatch):
    spy = Mock(wraps=repositories.show_repository_entry)
    monkeypatch.setattr(repositories, "show_repository_entry", spy)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="back"))
    repo_browser._actions(
        context=seeded_repository.context,
        repository="assets",
        targets=[seeded_repository.key],
    )
    assert spy.call_args.kwargs["include_checksum"] is False


@pytest.mark.parametrize(
    "argv", [["repo"], ["repo", "browse"], ["repo", "browse", "assets"]]
)
def test_repository_overview_and_direct_launch(
    repository_environment, ui, monkeypatch, argv
):
    browser, menu = _menus(
        monkeypatch=monkeypatch, events=[("back", None)], choices=["assets", "quit"]
    )
    assert run(argv=argv) == 0
    assert browser.call_args.kwargs["message"] == "assets"
    if len(argv) == 3:
        menu.assert_not_called()
    else:
        assert menu.call_count == 2
        options = menu.call_args_list[0].kwargs["options"]
        assert [key for key, _ in options] == [
            "assets",
            "artifacts",
            "payloads",
            "refresh",
            "quit",
        ]
        assert all(
            "0 tracked, 0 missing, 0 untracked" in label for _, label in options[:3]
        )
    assert not list(
        repository_environment.paths_service.server_data_directory.rglob(
            ".repository.json"
        )
    )


def test_repository_refresh_reads_metadata_and_preserves_state(
    seeded_repository, ui, monkeypatch
):
    seeded = seeded_repository
    service = seeded.service
    load = Mock(wraps=service.load_repository_metadata)
    monkeypatch.setattr(service, "load_repository_metadata", load)
    states = []

    def browse(message, items, state):
        states.append(state)
        if len(states) == 1:
            assert any("[tracked] report.txt" in item.label for item in items)
            state.category = "untracked"
            state.search = "external"
            state.selected_ids.add("untracked:loose file.txt")
            external = type(service)(repository_directory_path=seeded.root)
            external.load_repository_metadata(reconcile=False)
            external.create_file(content=b"new", name="external.txt")
            (seeded.root / "external loose.txt").write_text("fresh", encoding="utf-8")
            seeded.resource.path.unlink()
            return "refresh", None
        assert state.category == "untracked" and state.search == "external"
        assert state.selected_ids == {"untracked:loose file.txt"}
        assert any("external.txt" in item.label for item in items)
        assert any("[missing] report.txt" in item.label for item in items)
        assert any(item.id == "untracked:external loose.txt" for item in items)
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert states[0] is states[1]
    assert load.call_count == 2
    assert all(call.kwargs == {"reconcile": False} for call in load.call_args_list)


def test_repository_uninitialized_refresh_does_not_create_metadata(
    repository_environment, ui, monkeypatch
):
    root = repository_environment.paths_service.server_data_directory / "assets"
    root.mkdir(parents=True)
    (root / "loose.txt").write_text("loose", encoding="utf-8")
    browser, _ = _menus(
        monkeypatch=monkeypatch, events=[("refresh", None), ("back", None)], choices=[]
    )
    assert (
        repo_browser.run_repo_browser(
            context=repository_environment, repository="assets"
        )
        == 0
    )
    assert not (root / ".repository.json").exists()
    assert browser.call_args.kwargs["items"][0].id == "untracked:loose.txt"


def test_repository_corruption_isolated_in_overview(
    repository_environment, ui, monkeypatch, capsys
):
    root = repository_environment.paths_service.server_data_directory
    (root / "assets").mkdir(parents=True)
    metadata = root / "assets" / ".repository.json"
    metadata.write_text("corrupt", encoding="utf-8")
    (root / "payloads").mkdir()
    (root / "payloads" / "loose.txt").write_text("hello", encoding="utf-8")
    browser, menu = _menus(
        monkeypatch=monkeypatch,
        events=[("back", None)],
        choices=["assets", "payloads", "quit"],
    )
    assert repo_browser.run_repo_browser(context=repository_environment) == 0
    options = dict(menu.call_args_list[0].kwargs["options"])
    assert "[error]" in options["assets"]
    assert "0 tracked" in options["artifacts"]
    assert "1 untracked" in options["payloads"]
    assert browser.call_count == 1
    assert "assets" in capsys.readouterr().err
    assert metadata.read_text(encoding="utf-8") == "corrupt"


@pytest.mark.parametrize("action", ["open", "export", "delete"])
@pytest.mark.parametrize("untracked", [False, True])
@pytest.mark.parametrize("event", ["open", "actions"])
def test_repository_details_real_operations(
    seeded_repository, tmp_path, ui, monkeypatch, capsys, action, untracked, event
):
    seeded = seeded_repository
    load = Mock(wraps=seeded.service.load_repository_metadata)
    monkeypatch.setattr(seeded.service, "load_repository_metadata", load)
    key = "untracked:loose file.txt" if untracked else seeded.key
    source = seeded.root / "loose file.txt" if untracked else seeded.resource.path
    operation_name = {
        "open": "open_repository_entry",
        "export": "export_repository_entry",
        "delete": "delete_repository_entries",
    }[action]
    operation = Mock(wraps=getattr(repositories, operation_name))
    monkeypatch.setattr(repositories, operation_name, operation)
    viewer = Mock()
    monkeypatch.setattr(repositories, "open_path_in_viewer", viewer)
    export_directory = tmp_path / "export directory"
    export_directory.mkdir()
    filename = "loose file.txt" if untracked else "report.txt"
    destination = export_directory / filename
    destination.write_text("collision", encoding="utf-8")
    prompt = Mock(return_value=str(export_directory))
    monkeypatch.setattr(widgets, "prompt_text", prompt)
    browser, _ = _menus(
        monkeypatch=monkeypatch,
        events=[(event, key), ("back", None)],
        choices=[action],
    )
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert operation.called
    assert load.call_count >= 3
    assert all(call.kwargs == {"reconcile": False} for call in load.call_args_list)
    output = capsys.readouterr().out
    if event == "open":
        for field in (
            "ID:",
            "Path:",
            "Status:",
            "Type:",
            "Size:",
            "Created:",
            "Modified:",
            "MD5:",
            "Description:",
            "Data:",
        ):
            assert field in output
    assert f"Tip: consortium repo {action} assets" in output
    if untracked:
        assert "--untracked 'loose file.txt'" in output
    elif event == "open":
        assert "Browser description" in output and '"domain": "example"' in output
    if action == "export":
        assert destination.read_bytes() == source.read_bytes()
        assert operation.call_count == 2
        assert operation.call_args.kwargs["overwrite"] is True
        prompt.assert_called_once_with(message="Destination directory", default=".")
        assert "--overwrite" in output
        assert "Destination already exists" in ui.call_args.kwargs["message"]
    elif action == "open":
        viewer.assert_called_once()
        assert viewer.call_args.kwargs["path"].read_bytes() == source.read_bytes()
    else:
        assert not source.exists()
        assert key not in [item.id for item in browser.call_args.kwargs["items"]]
        assert "--yes" in output
    if action != "open":
        assert ui.call_args.kwargs["default"] is False
        assert ui.call_args.kwargs["danger"] is True


def test_repository_mixed_batch_delete(seeded_repository, ui, monkeypatch, capsys):
    seeded = seeded_repository
    calls = 0

    def browse(message, items, state):
        nonlocal calls
        calls += 1
        if calls == 1:
            state.selected_ids.update({seeded.key, "untracked:loose file.txt"})
            return "actions", None
        assert [item.id for item in items] == [seeded.missing_key]
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    monkeypatch.setattr(widgets, "select_one", Mock(return_value="delete"))
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert not seeded.resource.path.exists()
    assert not (seeded.root / "loose file.txt").exists()
    message = ui.call_args.kwargs["message"]
    assert seeded.key in message and "untracked:loose file.txt" in message
    assert (
        ui.call_args.kwargs["default"] is False
        and ui.call_args.kwargs["danger"] is True
    )
    output = capsys.readouterr().out
    assert output.count("Tip: consortium repo delete assets") == 2


@pytest.mark.parametrize("include_untracked", [False, True])
def test_repository_clear_actions(
    seeded_repository, ui, monkeypatch, capsys, include_untracked
):
    seeded = seeded_repository
    plan = Mock(wraps=repositories.plan_clear_repository)
    monkeypatch.setattr(repositories, "plan_clear_repository", plan)
    _menus(
        monkeypatch=monkeypatch,
        events=[("actions", None), ("back", None)],
        choices=["clear-all" if include_untracked else "clear"],
    )
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    plan.assert_called_once_with(
        context=seeded.context, repository="assets", include_untracked=include_untracked
    )
    assert not seeded.resource.path.exists()
    assert (seeded.root / "loose file.txt").exists() is (not include_untracked)
    assert "1 tracked, 1 missing" in ui.call_args.kwargs["message"]
    assert (
        ui.call_args.kwargs["default"] is False
        and ui.call_args.kwargs["danger"] is True
    )
    output = capsys.readouterr().out
    assert "Tip: consortium repo clear assets" in output and "--yes" in output
    assert ("--include-untracked" in output) is include_untracked


@pytest.mark.parametrize("event", ["open", "actions"])
def test_repository_disappearing_target(
    seeded_repository, ui, monkeypatch, capsys, event
):
    seeded = seeded_repository
    calls = 0

    def browse(message, items, state):
        nonlocal calls
        calls += 1
        if calls == 1:
            (seeded.root / "loose file.txt").unlink()
            return event, "untracked:loose file.txt"
        assert not any(item.id == "untracked:loose file.txt" for item in items)
        return "back", None

    monkeypatch.setattr(widgets, "run_list_browser", browse)
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert "does not exist" in capsys.readouterr().err


@pytest.mark.parametrize("event, expected", [("cancel", 130), ("back", 0)])
def test_repository_exit(repository_environment, ui, monkeypatch, event, expected):
    _menus(monkeypatch=monkeypatch, events=[(event, None)], choices=[])
    assert (
        repo_browser.run_repo_browser(
            context=repository_environment, repository="assets"
        )
        == expected
    )


def test_repository_overview_cancel(repository_environment, ui, monkeypatch):
    _menus(monkeypatch=monkeypatch, events=[], choices=[None])
    assert repo_browser.run_repo_browser(context=repository_environment) == 130


@pytest.mark.parametrize("answer", [False, None])
def test_component_uninstall_requires_explicit_confirmation(
    component_environment, ui, monkeypatch, capsys, answer
):
    manifest = _project(directory=component_environment.directory / "plugins" / "keep")
    ui.return_value = answer
    _menus(
        monkeypatch=monkeypatch,
        events=[("open", "plugins/keep"), ("back", None)],
        choices=["uninstall"],
    )
    assert (
        component_browser.run_component_browser(context=component_environment.context)
        == 0
    )
    assert manifest.exists()
    assert "Tip:" not in capsys.readouterr().out
    ui.assert_called_once_with(
        message="Uninstall plugins/keep?", default=False, danger=True
    )


@pytest.mark.parametrize("action", ["delete", "clear", "clear-all", "export"])
@pytest.mark.parametrize("answer", [False, None])
def test_repository_danger_actions_require_explicit_confirmation(
    seeded_repository, tmp_path, ui, monkeypatch, capsys, action, answer
):
    seeded = seeded_repository
    ui.return_value = answer
    export = tmp_path / "export"
    export.mkdir()
    (export / "report.txt").write_text("keep existing", encoding="utf-8")
    monkeypatch.setattr(widgets, "prompt_text", Mock(return_value=str(export)))
    _menus(
        monkeypatch=monkeypatch,
        events=[("actions", seeded.key), ("back", None)],
        choices=[action],
    )
    metadata_before = (seeded.root / ".repository.json").read_bytes()
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert seeded.resource.path.exists()
    assert (seeded.root / "loose file.txt").exists()
    assert (seeded.root / ".repository.json").read_bytes() == metadata_before
    assert (export / "report.txt").read_text(encoding="utf-8") == "keep existing"
    assert "Tip:" not in capsys.readouterr().out
    assert (
        ui.call_args.kwargs["default"] is False
        and ui.call_args.kwargs["danger"] is True
    )


def test_repository_missing_entry_has_only_delete_and_back(
    seeded_repository, ui, monkeypatch, capsys
):
    seeded = seeded_repository
    _browser, menu = _menus(
        monkeypatch=monkeypatch,
        events=[("open", seeded.missing_key), ("back", None)],
        choices=["back"],
    )
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 0
    )
    assert menu.call_args.kwargs["options"] == [("delete", "Delete"), ("back", "Back")]
    assert "Status: missing" in capsys.readouterr().out


def test_repository_overview_refreshes_counts(repository_environment, ui, monkeypatch):
    calls = 0

    def select(message, options):
        nonlocal calls
        calls += 1
        label = dict(options)["assets"]
        if calls == 1:
            assert "0 untracked" in label
            root = repository_environment.paths_service.assets_directory
            root.mkdir(parents=True, exist_ok=True)
            (root / "external.txt").write_text("external", encoding="utf-8")
            return "refresh"
        assert "1 untracked" in label and "8 bytes" in label
        return "quit"

    monkeypatch.setattr(widgets, "select_one", select)
    assert repo_browser.run_repo_browser(context=repository_environment) == 0
    assert calls == 2


def test_repository_direct_browse_handles_new_corruption(
    seeded_repository, ui, monkeypatch, capsys
):
    seeded = seeded_repository

    def browse(message, items, state):
        (seeded.root / ".repository.json").write_text("corrupt", encoding="utf-8")
        return "refresh", None

    browser = Mock(side_effect=browse)
    monkeypatch.setattr(widgets, "run_list_browser", browser)
    assert (
        repo_browser.run_repo_browser(context=seeded.context, repository="assets") == 1
    )
    browser.assert_called_once()
    assert "assets" in capsys.readouterr().err


@pytest.mark.parametrize("keys, expected", [("\x03", 130), ("\x1b", 0)])
@pytest.mark.parametrize("group", ["component", "repo"])
def test_browser_exit_keys_with_pipe_input(
    component_environment, ui, monkeypatch, group, keys, expected
):
    from prompt_toolkit.application import create_app_session
    from prompt_toolkit.input import create_pipe_input
    from prompt_toolkit.output import DummyOutput

    # Empty lists exercise exit keys without constructing repository services.
    if group == "repo":
        monkeypatch.setattr(
            repositories, "list_repository_entries", Mock(return_value=[])
        )
        with (
            create_pipe_input() as pipe,
            create_app_session(input=pipe, output=DummyOutput()),
        ):
            pipe.send_text(keys)
            assert (
                repo_browser.run_repo_browser(
                    context=component_environment.context, repository="assets"
                )
                == expected
            )
    else:
        with (
            create_pipe_input() as pipe,
            create_app_session(input=pipe, output=DummyOutput()),
        ):
            pipe.send_text(keys)
            assert (
                component_browser.run_component_browser(
                    context=component_environment.context
                )
                == expected
            )


def test_legacy_scripts_deleted_and_install_scripts_preserved():
    scripts = pathlib.Path(__file__).resolve().parents[2] / "scripts"
    assert not (scripts / "manage_components.py").exists()
    assert not (scripts / "manage_repository.py").exists()
    for name in (
        "install.sh",
        "install.ps1",
        "generate_distilled_mitre_attack_data.py",
    ):
        assert (scripts / name).is_file()


@pytest.mark.parametrize(
    "argv",
    [
        ["component", "--help"],
        ["repo", "--help"],
        ["account", "--help"],
        ["component", "list", "--json"],
        ["repo", "list", "--json"],
    ],
)
def test_noninteractive_browser_imports_are_lazy(tmp_path, argv):
    from consortium.server.services.paths_service import PathsService

    shutil.copy2(
        PathsService().role_permissions_json_file, tmp_path / "role_permissions.json"
    )
    script = """
import sys
from pathlib import Path
from types import SimpleNamespace
from consortium.cli.context import CLIContext
from consortium.cli.main import run
from consortium.cli.commands import repo
argv = __import__('json').loads(sys.argv[2])
root = Path(sys.argv[1])
if argv[0] == 'component':
    CLIContext.paths_service = property(lambda self: SimpleNamespace(components_directory=root))
elif argv[0] == 'repo':
    repo.CLIContext = lambda **kwargs: CLIContext(server_data_directory=root, **kwargs)
try:
    code = run(argv=argv)
except SystemExit as error:
    code = error.code
assert code == 0
for name in ('consortium.cli.ui.widgets', 'consortium.cli.ui.component_browser', 'consortium.cli.ui.repo_browser', 'consortium.cli.ui.account_browser'):
    assert name not in sys.modules, name
if '--help' in argv:
    assert 'consortium.server.server_services' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), json.dumps(argv)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
