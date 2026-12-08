import asyncio
import pathlib
import uuid
from unittest.mock import MagicMock

import pytest

from consortium.framework._core.components.component_status import State
from consortium.framework.plugins import BasePlugin
from consortium.framework.signal_exceptions.plugins_signal_exceptions import (
    PluginSetupError as PluginSetupSignalError,
    PluginStopError as PluginStopSignalError,
    PluginTeardownError as PluginTeardownSignalError,
)
from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentAlreadyRegisteredError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginSetupError,
    PluginTeardownError,
)
from consortium.server.services.component_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.component_registry_services.plugin_registry_service import (
    PluginRegistryService,
)
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]
_UNLOAD = {"timeout": 0.2, "force_unload": False}

# A real PluginRegistryService and PluginLoaderService loading and unloading plugins
# defined here through the public registry methods. Each plugin records the hooks it
# ran; a hook can be made to fail by giving it an exception, or to never return.


class _Plugin(BasePlugin):
    label = "tests.registry_plugin"
    name = "Registry Plugin"
    description = "Plugin for the plugin registry tests."
    version = "0.1.0"
    authors = {"test"}
    autostart = False

    def __init__(self, autostart: bool = False, **failures):
        super().__init__()
        self.label = f"tests.registry_plugin_{uuid.uuid4().hex}"
        self.autostart = autostart
        self.calls: list[str] = []
        self._failures = failures

    async def _run(self, hook: str):
        self.calls.append(hook)
        failure = self._failures.get(hook)
        if failure == "hang":
            await asyncio.Event().wait()
        elif failure is not None:
            raise failure

    async def on_setup(self):
        await self._run("on_setup")

    async def on_teardown(self):
        await self._run("on_teardown")

    async def on_started(self):
        await self._run("on_started")

    async def on_running(self):
        await asyncio.Event().wait()

    async def on_stopped(self):
        await self._run("on_stopped")

    async def on_cancelled(self):
        await self._run("on_cancelled")


@pytest.fixture
def registry():
    app_service = make_app_service()
    return PluginRegistryService(
        app_service=app_service,
        plugin_store_service=MagicMock(),
        component_loader_service=PluginLoaderService(
            app_service=app_service,
            plugin_store_service=MagicMock(),
            release_service=ReleaseService(
                release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
            ),
            paths_service=make_mock_paths_service(),
            get_component_services=MagicMock(),
        ),
        component_framework_directory=_CONSORTIUM_ROOT,
    )


async def _load(registry, plugin):
    return await registry.load_component(component=plugin, context={"timeout": 1})


async def _unload(registry, plugin, **context):
    await registry.unload_component_by_component_id(
        component_id=plugin.plugin_id,
        context=_UNLOAD | {"logger": MagicMock()} | context,
    )


async def _running(registry, autostart_plugin):
    await _load(registry, autostart_plugin)
    async with asyncio.timeout(1):
        while autostart_plugin.status.state != State.RUNNING:
            await asyncio.sleep(0.001)
    return autostart_plugin


@pytest.mark.parametrize("autostart", [False, True])
async def test_loading_sets_a_plugin_up_and_starts_it_only_with_autostart(
    registry, autostart
):
    plugin = await _load(registry, _Plugin(autostart=autostart))
    if autostart:
        async with asyncio.timeout(1):
            while plugin.status.state != State.RUNNING:
                await asyncio.sleep(0.001)

    assert plugin.calls == (["on_setup", "on_started"] if autostart else ["on_setup"])
    assert registry.get_all_components() == [plugin]
    assert registry.get_component_by_component_id(component_id=plugin.plugin_id) is (
        plugin
    )


async def test_a_plugin_id_is_validated_before_setup(registry):
    existing = await _load(registry, _Plugin())
    duplicate = _Plugin()
    duplicate.plugin_id = existing.plugin_id

    with pytest.raises(ComponentAlreadyRegisteredError):
        await _load(registry, duplicate)

    assert duplicate.calls == []


@pytest.mark.parametrize(
    "error",
    [PluginSetupSignalError(message="bad config"), RuntimeError("setup failed")],
    ids=["signal", "unhandled"],
)
async def test_a_plugin_that_fails_setup_is_not_started_torn_down_or_loaded(
    registry, error
):
    plugin = _Plugin(autostart=True, on_setup=error)

    with pytest.raises(PluginSetupError):
        await _load(registry, plugin)

    assert plugin.calls == ["on_setup"]
    assert registry.get_all_components() == []


async def test_a_plugin_whose_autostart_times_out_is_torn_down_and_not_loaded(
    registry,
):
    plugin = _Plugin(autostart=True, on_started="hang")

    with pytest.raises(TimeoutError):
        await registry.load_component(component=plugin, context={"timeout": 0.05})

    assert plugin.calls == ["on_setup", "on_started", "on_teardown"]
    assert registry.get_all_components() == []


@pytest.mark.parametrize("running", [False, True])
async def test_unloading_stops_a_running_plugin_then_tears_it_down(registry, running):
    plugin = (
        await _running(registry, _Plugin(autostart=True))
        if running
        else await _load(registry, _Plugin())
    )
    plugin.calls.clear()

    await _unload(registry, plugin)

    assert plugin.calls == (
        ["on_stopped", "on_teardown"] if running else ["on_teardown"]
    )
    assert registry.get_all_components() == []


@pytest.mark.parametrize(
    "error",
    [PluginTeardownSignalError(message="refused"), RuntimeError("teardown failed")],
    ids=["signal", "unhandled"],
)
async def test_a_teardown_failure_keeps_the_plugin_unless_forced(registry, error):
    plugin = await _load(registry, _Plugin(on_teardown=error))

    with pytest.raises(PluginTeardownError):
        await _unload(registry, plugin)
    assert registry.get_all_components() == [plugin]

    await _unload(registry, plugin, force_unload=True)
    assert registry.get_all_components() == []


# A failed stop leaves the plugin RUNNING (a signalled refusal), STOPPING (on_stopped
# hung past the timeout) or FATAL (on_stopped raised). Unforced, the plugin stays loaded;
# forced, it is cancelled when it is still RUNNING and unloaded in every case, even when
# cancelling it fails too.
@pytest.mark.parametrize(
    ("on_stopped", "on_cancelled", "cancelled"),
    [
        (PluginStopSignalError(message="refused"), None, True),
        (PluginStopSignalError(message="refused"), RuntimeError("cancel failed"), True),
        ("hang", None, False),
        (RuntimeError("stop failed"), None, False),
    ],
    ids=["refused", "refused, cancel fails", "hangs", "raises"],
)
async def test_a_plugin_that_fails_to_stop_is_only_unloaded_when_forced(
    registry, on_stopped, on_cancelled, cancelled
):
    failures = {"on_stopped": on_stopped}
    if on_cancelled is not None:
        failures["on_cancelled"] = on_cancelled
    plugin = await _running(registry, _Plugin(autostart=True, **failures))

    if on_stopped != "hang":
        # The hang case is the timeout bug pinned in test_plugins_service.py: the
        # unforced unload succeeds instead of raising.
        with pytest.raises(Exception):  # noqa: B017
            await _unload(registry, plugin)
        assert registry.get_all_components() == [plugin]

    plugin.calls.clear()
    await _unload(registry, plugin, force_unload=True, timeout=0.05)

    assert ("on_cancelled" in plugin.calls) is cancelled
    assert registry.get_all_components() == []
