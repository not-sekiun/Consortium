import asyncio
import json
import pathlib
import shutil
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from packaging.requirements import Requirement

from consortium.framework._core.components.component_status import State
from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentDependencyNotFoundError,
    IncompatibleComponentDependencyVersionError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    DuplicatePluginLabelError,
    PluginNotFoundError,
    PluginStopTimeoutError,
)
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin

pytestmark = pytest.mark.anyio

_HERE = pathlib.Path(__file__).parent
_MOCK_PLUGINS = _HERE / "mocks" / "plugins"
_CONSORTIUM_ROOT = _HERE.parent.parent
_VALID_LABEL = "consortium.tests.services.mock_plugin_valid"

# Every test runs a real PluginsService over real plugin directories: the mock plugins
# shipped with the tests, or plugins written into a temporary plugins directory.


@pytest.fixture(scope="module")
def release_service():
    return ReleaseService(release_json_file=_CONSORTIUM_ROOT / "data" / "release.json")


# Plugins are imported by their path below `consortium_root`, so plugins written by a
# test use the test's temporary directory as the root.
def _plugins_service(
    release_service,
    plugins_directory: pathlib.Path,
    consortium_root: pathlib.Path = _CONSORTIUM_ROOT,
):
    return PluginsService(
        app_service=make_app_service(),
        plugin_store_service=MagicMock(),
        release_service=release_service,
        paths_service=make_mock_paths_service(
            plugins_directory=plugins_directory, consortium_root=consortium_root
        ),
        get_component_services=MagicMock(),
    )


@pytest.fixture
def plugins_service(release_service):
    return _plugins_service(release_service, _MOCK_PLUGINS)


# A plugins directory importable as a top-level package with a name unique to the test,
# so the modules of plugins written by different tests never collide in `sys.modules`.
@pytest.fixture
def plugins_directory(tmp_path, monkeypatch) -> pathlib.Path:
    monkeypatch.syspath_prepend(str(tmp_path))
    directory = tmp_path / f"plugins_{uuid.uuid4().hex}"
    directory.mkdir()
    return directory


@pytest.fixture
def tmp_plugins_service(release_service, plugins_directory):
    return _plugins_service(
        release_service, plugins_directory, consortium_root=plugins_directory.parent
    )


_RUNS_UNTIL_STOPPED = """
    async def on_running(self):
        await asyncio.Event().wait()
"""
_NEVER_STOPS = (
    _RUNS_UNTIL_STOPPED
    + """
    async def on_stopped(self):
        await asyncio.Event().wait()
"""
)
_FAILS_TEARDOWN = """
    async def on_teardown(self):
        raise RuntimeError("teardown failed")
"""


# Writes a plugin with `label` into `directory`, with `hooks` added to its class body.
# `package` puts the entry point module in a subpackage below the manifest.
def _write_plugin(
    directory: pathlib.Path, label: str, hooks: str = "", package: str = ""
) -> pathlib.Path:
    module_directory = directory / package if package else directory
    module_directory.mkdir(parents=True)
    if package:
        (module_directory / "__init__.py").write_text("", encoding="utf-8")
    source = f'''import asyncio

from consortium.framework.plugins import BasePlugin


class Plugin(BasePlugin):
    label = "{label}"
    name = "{label}"
    description = "Plugin written by the plugins service tests."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {{"test"}}
    autostart = False
{hooks}'''
    (module_directory / "plugin.py").write_text(source, encoding="utf-8")
    entry_point = f"{package}.plugin:Plugin" if package else "plugin:Plugin"
    (directory / "manifest.json").write_text(
        json.dumps({"entry_point": entry_point, "enabled": True}), encoding="utf-8"
    )
    return directory


async def _start(service, plugin) -> None:
    # `start` returns once the plugin is started; its main loop begins on a task.
    await service.start_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    async with asyncio.timeout(1):
        while plugin.status.state != State.RUNNING:
            await asyncio.sleep(0.001)


def test_discovery_honours_the_enabled_flag(plugins_service):
    assert (
        plugins_service.get_plugin_from_directory(
            directory=_MOCK_PLUGINS / "mock_plugin_valid"
        ).label
        == _VALID_LABEL
    )
    disabled = _MOCK_PLUGINS / "mock_plugin_disabled"
    assert plugins_service.get_plugin_from_directory(directory=disabled) is None
    assert (
        plugins_service.get_plugin_from_directory(
            directory=disabled, ignore_enabled_flag=True
        )
        is not None
    )

    retrieved, _, _ = plugins_service.get_all_plugins_from_directory(
        directory=_MOCK_PLUGINS
    )
    assert _VALID_LABEL in {plugin.label for plugin in retrieved}


async def test_a_loaded_plugin_can_be_found_and_unloaded(plugins_service):
    plugin = await plugins_service.load_plugin_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_valid"
    )
    plugin_id = plugin.plugin_id

    assert plugins_service.get_all_plugins() == [plugin]
    assert plugins_service.get_plugin_by_plugin_id(plugin_id=plugin_id) is plugin
    assert plugins_service.get_plugins_by_label(label=_VALID_LABEL) == [plugin]

    await plugins_service.unload_plugin_by_plugin_id(plugin_id=plugin_id)

    assert plugins_service.get_all_plugins() == []
    with pytest.raises(PluginNotFoundError):
        plugins_service.get_plugin_by_plugin_id(plugin_id=plugin_id)


@pytest.mark.parametrize(
    ("action", "final_state"),
    [("stop", State.STOPPED), ("cancel", State.CANCELLED)],
)
async def test_a_running_plugin_can_be_stopped_or_cancelled(
    tmp_plugins_service, plugins_directory, action, final_state
):
    service = tmp_plugins_service
    directory = _write_plugin(
        plugins_directory / "long_running", "tests.long_running", _RUNS_UNTIL_STOPPED
    )
    plugin = await service.load_plugin_from_directory(directory=directory)
    await _start(service, plugin)

    await getattr(service, f"{action}_plugin_by_plugin_id")(plugin_id=plugin.plugin_id)

    assert plugin.status.state == final_state
    await service.unload_plugin_by_plugin_id(plugin_id=plugin.plugin_id)


@pytest.mark.parametrize(
    "conflict", ["label", "missing_dependency", "incompatible_dependency"]
)
async def test_load_plugin_validates_before_setup(plugins_service, conflict):
    existing = Plugin()
    plugins_service.register_plugin(plugin=existing)
    plugin = Plugin()
    plugin.on_setup = AsyncMock()
    if conflict == "label":
        expected_error = DuplicatePluginLabelError
    else:
        plugin.label = "tests.dependent_plugin"
        if conflict == "missing_dependency":
            plugin.component_dependencies = {Requirement("tests.missing_plugin>=1")}
            expected_error = ComponentDependencyNotFoundError
        else:
            plugin.component_dependencies = {Requirement(f"{existing.label}>=1")}
            expected_error = IncompatibleComponentDependencyVersionError

    with pytest.raises(expected_error):
        await plugins_service.load_plugin(plugin=plugin)

    plugin.on_setup.assert_not_awaited()
    assert plugins_service.get_all_plugins() == [existing]


async def test_framework_plugins_load_the_enabled_plugins_in_the_directory(
    tmp_plugins_service, plugins_directory
):
    shutil.copytree(_MOCK_PLUGINS / "mock_plugin_valid", plugins_directory / "valid")
    shutil.copytree(
        _MOCK_PLUGINS / "mock_plugin_disabled", plugins_directory / "disabled"
    )
    service = tmp_plugins_service

    await service.load_framework_plugins()

    assert [plugin.label for plugin in service.get_all_plugins()] == [_VALID_LABEL]


async def test_reload_replaces_every_plugin_that_unloads_cleanly(
    tmp_plugins_service, plugins_directory
):
    for name in ("first", "second"):
        _write_plugin(plugins_directory / name, f"tests.{name}")
    service = tmp_plugins_service
    await service.load_framework_plugins()
    before = {plugin.label: plugin.plugin_id for plugin in service.get_all_plugins()}

    await service.reload_framework_plugins(timeout=1)

    after = {plugin.label: plugin.plugin_id for plugin in service.get_all_plugins()}
    assert after.keys() == before.keys() == {"tests.first", "tests.second"}
    assert all(after[label] != before[label] for label in after)


@pytest.mark.parametrize("package", ["", "inner"], ids=["flat", "nested"])
async def test_reload_keeps_a_plugin_that_failed_to_unload_without_loading_it_twice(
    tmp_plugins_service, plugins_directory, package, monkeypatch
):
    # A plugin is recognised as still loaded whether its entry point module is the
    # manifest's folder or a subpackage below it. A second load would only log a
    # duplicate label error, so the reload's load attempts are watched directly.
    directory = _write_plugin(
        plugins_directory / "stuck", "tests.stuck", _FAILS_TEARDOWN, package=package
    )
    service = tmp_plugins_service
    stuck = await service.load_plugin_from_directory(directory=directory)
    load = AsyncMock(wraps=service.load_plugin_from_directory)
    monkeypatch.setattr(service, "load_plugin_from_directory", load)

    await service.reload_framework_plugins()

    load.assert_not_awaited()
    assert service.get_all_plugins() == [stuck]
    await service.unload_plugin_by_plugin_id(
        plugin_id=stuck.plugin_id, force_unload=True
    )


@pytest.mark.xfail(
    strict=True,
    reason=(
        "PluginRegistryService._component_unload_procedure: _stop_plugin swallows the "
        "CancelledError asyncio.wait_for uses to time it out, so the timeout never "
        "raises and the plugin is unloaded without force_unload"
    ),
)
async def test_unloading_a_plugin_that_does_not_stop_in_time_fails_unless_forced(
    tmp_plugins_service, plugins_directory
):
    service = tmp_plugins_service
    stuck = await service.load_plugin_from_directory(
        directory=_write_plugin(
            plugins_directory / "stuck", "tests.stuck", _NEVER_STOPS
        )
    )
    await _start(service, stuck)

    with pytest.raises(PluginStopTimeoutError):
        await service.unload_plugin_by_plugin_id(
            plugin_id=stuck.plugin_id, timeout=0.05
        )
    assert service.get_all_plugins() == [stuck]
