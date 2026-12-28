import asyncio
import gc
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
from consortium.framework.event_hooks import BaseEventHook, EventType
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    DuplicateExtensionLabelError,
    ExtensionDependencyNotFoundError,
    IncompatibleExtensionDependencyVersionError,
)
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginNotFoundError,
    PluginStopTimeoutError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.events_service import EventsService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.plugins_service import PluginsService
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
# shipped with the tests, or plugins written into a temporary plugins directory. Plugins
# are loaded and unloaded through the extensions service the plugins service is a view
# over: `plugins.extensions`, with the kind `plugins.kind`.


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
        release_service=release_service,
        paths_service=make_mock_paths_service(
            extensions_directory=plugins_directory, consortium_root=consortium_root
        ),
        extension_services=MagicMock(),
    )


@pytest.fixture
def plugins(release_service):
    return _plugins_service(release_service, _MOCK_PLUGINS)


@pytest.fixture
def plugins_directory(extension_directory) -> pathlib.Path:
    return extension_directory


@pytest.fixture
def tmp_plugins(release_service, plugins_directory):
    return _plugins_service(
        release_service, plugins_directory, consortium_root=plugins_directory.parent
    )


_RUNS_UNTIL_STOPPED = """
    async def on_running(self):
        await self.stop_event.wait()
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
        json.dumps({"entry_point": "plugin:Plugin", "enabled": True, "type": "plugin"}),
        encoding="utf-8",
    )
    return directory


async def _start(service, plugin) -> None:
    # `start` returns once the plugin is started; its main loop begins on a task.
    await service.start_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    async with asyncio.timeout(1):
        while plugin.status.state != State.RUNNING:
            await asyncio.sleep(0.001)


async def test_a_loaded_plugin_can_be_found_and_unloaded(plugins):
    service = plugins.service
    plugin = await plugins.extensions.load_extension_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_valid", kind=plugins.kind
    )
    plugin_id = plugin.plugin_id

    assert service.get_all_plugins() == [plugin]
    assert service.get_plugin_by_plugin_id(plugin_id=plugin_id) is plugin
    assert service.get_plugin_by_label(label=_VALID_LABEL) is plugin

    await plugins.extensions.unload_extension(label=_VALID_LABEL)

    assert service.get_all_plugins() == []
    with pytest.raises(PluginNotFoundError):
        service.get_plugin_by_plugin_id(plugin_id=plugin_id)
    with pytest.raises(PluginNotFoundError):
        service.get_plugin_by_label(label=_VALID_LABEL)


async def test_a_background_restart_that_fails_is_not_reported_by_asyncio(plugins):
    plugin = await plugins.extensions.load_extension_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_valid", kind=plugins.kind
    )
    # Tests can share an event loop, and asyncio reports the unfinished tasks of an earlier
    # one when they are collected.
    gc.collect()
    reported = []
    asyncio.get_running_loop().set_exception_handler(
        lambda loop, context: reported.append(context)
    )

    # It is not running, so it cannot be stopped.
    await plugins.service.restart_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    await asyncio.sleep(0.01)
    # The plugin refers to the last task that started or stopped it, and asyncio reports a
    # task only once nothing does.
    await plugins.extensions.unload_extension(label=_VALID_LABEL)
    del plugin
    gc.collect()

    assert reported == []


async def test_a_label_no_plugin_has_is_not_found(plugins):
    with pytest.raises(PluginNotFoundError):
        plugins.service.get_plugin_by_label(label=_VALID_LABEL)


class _Hook(BaseEventHook):
    label = "tests.a_hook_with_a_label"
    name = "Hook"
    description = "An event hook that shares the registry with the plugins."
    version = "0.1.0"
    authors = {"test"}
    event_types = {EventType.AGENT_REGISTERED}

    async def on_triggered(self, event):
        pass


async def test_the_label_of_an_extension_of_another_kind_is_not_found(release_service):
    plugin_kind = PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel())
    hook_kind = EventHookKind(
        events_service=EventsService(),
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    registry = ExtensionRegistry()
    extensions = ExtensionsService(
        kinds=[hook_kind, plugin_kind],
        registry=registry,
        release_service=release_service,
        paths_service=make_mock_paths_service(extensions_directory=_MOCK_PLUGINS),
        app_service=make_app_service(),
        get_extension_services=MagicMock(),
        extensions_directory=_MOCK_PLUGINS,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    service = PluginsService(
        extension_registry=registry,
        plugin_kind=plugin_kind,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    plugin = await extensions.load_extension(loaded=Plugin(), kind=plugin_kind)
    hook = await extensions.load_extension(loaded=_Hook(), kind=hook_kind)

    assert service.get_plugin_by_label(label=plugin.label) is plugin
    with pytest.raises(PluginNotFoundError):
        service.get_plugin_by_label(label=hook.label)


@pytest.mark.parametrize(
    ("action", "final_state"),
    [("stop", State.STOPPED), ("cancel", State.CANCELLED)],
)
async def test_a_running_plugin_can_be_stopped_or_cancelled(
    tmp_plugins, plugins_directory, action, final_state
):
    service = tmp_plugins.service
    directory = _write_plugin(
        plugins_directory / "long_running", "tests.long_running", _RUNS_UNTIL_STOPPED
    )
    plugin = await tmp_plugins.extensions.load_extension_from_directory(
        directory=directory, kind=tmp_plugins.kind
    )
    await _start(service, plugin)

    await getattr(service, f"{action}_plugin_by_plugin_id")(plugin_id=plugin.plugin_id)

    assert plugin.status.state == final_state
    await tmp_plugins.extensions.unload_extension(label=plugin.label)


@pytest.mark.parametrize(
    "conflict", ["label", "missing_dependency", "incompatible_dependency"]
)
async def test_load_plugin_validates_before_setup(plugins, conflict):
    existing = Plugin()
    await plugins.extensions.load_extension(loaded=existing, kind=plugins.kind)
    plugin = Plugin()
    plugin.on_setup = AsyncMock()
    if conflict == "label":
        expected_error = DuplicateExtensionLabelError
    else:
        plugin.label = "tests.dependent_plugin"
        if conflict == "missing_dependency":
            plugin.extension_dependencies = {Requirement("tests.missing_plugin>=1")}
            expected_error = ExtensionDependencyNotFoundError
        else:
            plugin.extension_dependencies = {Requirement(f"{existing.label}>=1")}
            expected_error = IncompatibleExtensionDependencyVersionError

    with pytest.raises(expected_error):
        await plugins.extensions.load_extension(loaded=plugin, kind=plugins.kind)

    plugin.on_setup.assert_not_awaited()
    assert plugins.service.get_all_plugins() == [existing]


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
    tmp_plugins, plugins_directory, path
):
    directory = plugins_directory / "with_helper"
    _write_plugin(directory, "tests.with_helper", _READS_HELPER)
    (directory / "helper.py").write_text('VALUE = "first"\n', encoding="utf-8")
    extensions, kind = tmp_plugins.extensions, tmp_plugins.kind
    first = await extensions.load_extension_from_directory(
        directory=directory, kind=kind
    )
    assert first.helper_value == "first"

    (directory / "helper.py").write_text(
        'VALUE = "the second version"\n', encoding="utf-8"
    )
    if path == "reload":
        second = await extensions.reload_extension(label=first.label)
    else:
        await extensions.unload_extension(label=first.label)
        second = await extensions.load_extension_from_directory(
            directory=directory, kind=kind
        )

    assert second.helper_value == "the second version"
    assert first.helper_value == "first"


async def test_a_module_imported_from_the_plugin_directory_under_another_name_is_reloaded(
    tmp_plugins, plugins_directory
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
    extensions, kind = tmp_plugins.extensions, tmp_plugins.kind
    try:
        first = await extensions.load_extension_from_directory(
            directory=directory, kind=kind
        )
        await extensions.unload_extension(label=first.label)
        helper_file.write_text('VALUE = "the second version"\n', encoding="utf-8")
        second = await extensions.load_extension_from_directory(
            directory=directory, kind=kind
        )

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
    tmp_plugins, plugins_directory
):
    directory = plugins_directory / "with_helper"
    _write_plugin(directory, "tests.with_helper", _READS_HELPER)
    (directory / "helper.py").write_text('VALUE = "first"\n', encoding="utf-8")
    extensions, kind = tmp_plugins.extensions, tmp_plugins.kind
    plugin = await extensions.load_extension_from_directory(
        directory=directory, kind=kind
    )
    helper = f"{plugins_directory.name}.with_helper.helper"
    assert _plugin_modules(directory) >= {helper}

    await extensions.unload_extension(label=plugin.label)
    (directory / "helper.py").unlink()
    (directory / "plugin.py").unlink()
    _write_plugin(plugins_directory / "rewritten", "tests.with_helper")
    shutil.copy(plugins_directory / "rewritten" / "plugin.py", directory / "plugin.py")
    await extensions.load_extension_from_directory(directory=directory, kind=kind)

    assert helper not in _plugin_modules(directory)


async def test_unloading_a_plugin_that_does_not_stop_in_time_fails_unless_forced(
    tmp_plugins, plugins_directory
):
    service = tmp_plugins.service
    stuck = await tmp_plugins.extensions.load_extension_from_directory(
        directory=_write_plugin(
            plugins_directory / "stuck", "tests.stuck", _NEVER_STOPS
        ),
        kind=tmp_plugins.kind,
    )
    await _start(service, stuck)

    with pytest.raises(PluginStopTimeoutError):
        await tmp_plugins.extensions.unload_extension(label=stuck.label, timeout=0.05)
    assert service.get_all_plugins() == [stuck]
