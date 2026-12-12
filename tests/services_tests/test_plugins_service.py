import asyncio
import json
import os
import pathlib
import shutil
import sys
import uuid
from unittest.mock import AsyncMock, MagicMock

import pytest
from packaging.requirements import Requirement

from consortium.api.models.enums import State
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyNotFoundError,
    IncompatibleExtensionDependencyVersionError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    DuplicatePluginLabelError,
    PluginNotFoundError,
    PluginStopTimeoutError,
)
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import build_plugins_service, make_app_service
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


def _plugins_service(
    release_service,
    plugins_directory: pathlib.Path,
    consortium_root: pathlib.Path = _CONSORTIUM_ROOT,
):
    return build_plugins_service(
        app_service=make_app_service(),
        plugin_store_service=MagicMock(),
        release_service=release_service,
        paths_service=make_mock_paths_service(
            plugins_directory=plugins_directory, consortium_root=consortium_root
        ),
        extension_services=MagicMock(),
    )


@pytest.fixture
def plugins_service(release_service):
    return _plugins_service(release_service, _MOCK_PLUGINS)


@pytest.fixture
def plugins_directory(extension_directory) -> pathlib.Path:
    return extension_directory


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


# Writes a plugin with `label` into `directory`, with `hooks` added to its class body.
def _write_plugin(directory: pathlib.Path, label: str, hooks: str = "") -> pathlib.Path:
    directory.mkdir(parents=True)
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
    (directory / "plugin.py").write_text(source, encoding="utf-8")
    (directory / "manifest.json").write_text(
        json.dumps({"entry_point": "plugin:Plugin", "enabled": True}), encoding="utf-8"
    )
    return directory


async def _start(service, plugin) -> None:
    # `start` returns once the plugin is started; its main loop begins on a task.
    await service.start_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    async with asyncio.timeout(1):
        while plugin.status.state != State.RUNNING:
            await asyncio.sleep(0.001)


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
    await plugins_service.load_plugin(plugin=existing)
    plugin = Plugin()
    plugin.on_setup = AsyncMock()
    if conflict == "label":
        expected_error = DuplicatePluginLabelError
    else:
        plugin.label = "tests.dependent_plugin"
        if conflict == "missing_dependency":
            plugin.extension_dependencies = {Requirement("tests.missing_plugin>=1")}
            expected_error = ExtensionDependencyNotFoundError
        else:
            plugin.extension_dependencies = {Requirement(f"{existing.label}>=1")}
            expected_error = IncompatibleExtensionDependencyVersionError

    with pytest.raises(expected_error):
        await plugins_service.load_plugin(plugin=plugin)

    plugin.on_setup.assert_not_awaited()
    assert plugins_service.get_all_plugins() == [existing]


# The plugin reads a value from a helper module next to it, and the helper (a different
# length each time, so a cached bytecode file is never reused) changes between loads.
_READS_HELPER = "    from .helper import VALUE as helper_value\n"


def _plugin_modules(directory: pathlib.Path) -> set[str]:
    package = ".".join(directory.relative_to(directory.parents[1]).parts)
    return {
        name
        for name in sys.modules
        if name == package or name.startswith(package + ".")
    }


@pytest.mark.parametrize("path", ["unload and load", "reload"])
async def test_loading_a_plugin_again_imports_all_of_its_modules_again(
    tmp_plugins_service, plugins_directory, path
):
    directory = plugins_directory / "with_helper"
    _write_plugin(directory, "tests.with_helper", _READS_HELPER)
    (directory / "helper.py").write_text('VALUE = "first"\n', encoding="utf-8")
    service = tmp_plugins_service
    first = await service.load_plugin_from_directory(directory=directory)
    assert first.helper_value == "first"

    (directory / "helper.py").write_text(
        'VALUE = "the second version"\n', encoding="utf-8"
    )
    if path == "reload":
        second = await service.reload_plugin_by_plugin_id(plugin_id=first.plugin_id)
    else:
        await service.unload_plugin_by_plugin_id(plugin_id=first.plugin_id)
        second = await service.load_plugin_from_directory(directory=directory)

    assert second.helper_value == "the second version"
    assert first.helper_value == "first"


async def test_a_module_imported_from_the_plugin_directory_under_another_name_is_reloaded(
    tmp_plugins_service, plugins_directory
):
    # The plugin puts its own directory on `sys.path` and imports a helper from it as a
    # top-level module, so the helper's name is not below the plugin's package.
    helper = f"loose_helper_{uuid.uuid4().hex}"
    directory = plugins_directory / "loose_helper"
    _write_plugin(
        directory,
        "tests.loose_helper",
        "    import os as _os\n"
        "    import sys as _sys\n"
        "    _sys.path.insert(0, _os.path.dirname(__file__))\n"
        f"    from {helper} import VALUE as helper_value\n",
    )
    helper_file = directory / f"{helper}.py"
    helper_file.write_text('VALUE = "first"\n', encoding="utf-8")
    service = tmp_plugins_service
    try:
        first = await service.load_plugin_from_directory(directory=directory)
        await service.unload_plugin_by_plugin_id(plugin_id=first.plugin_id)
        helper_file.write_text('VALUE = "the second version"\n', encoding="utf-8")
        second = await service.load_plugin_from_directory(directory=directory)

        assert first.helper_value == "first"
        assert second.helper_value == "the second version"
    finally:
        sys.modules.pop(helper, None)
        sys.path[:] = [
            entry
            for entry in sys.path
            if os.path.normcase(os.path.abspath(entry))
            != os.path.normcase(os.path.abspath(directory))
        ]


async def test_a_module_the_plugin_no_longer_imports_is_not_left_loaded(
    tmp_plugins_service, plugins_directory
):
    directory = plugins_directory / "with_helper"
    _write_plugin(directory, "tests.with_helper", _READS_HELPER)
    (directory / "helper.py").write_text('VALUE = "first"\n', encoding="utf-8")
    service = tmp_plugins_service
    plugin = await service.load_plugin_from_directory(directory=directory)
    helper = f"{plugins_directory.name}.with_helper.helper"
    assert _plugin_modules(directory) >= {helper}

    await service.unload_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    (directory / "helper.py").unlink()
    (directory / "plugin.py").unlink()
    _write_plugin(plugins_directory / "rewritten", "tests.with_helper")
    shutil.copy(plugins_directory / "rewritten" / "plugin.py", directory / "plugin.py")
    await service.load_plugin_from_directory(directory=directory)

    assert helper not in _plugin_modules(directory)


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
