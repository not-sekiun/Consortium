import asyncio
import pathlib
import uuid
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.api.models.enums import State
from consortium.framework.framework_exceptions.plugins_framework_exceptions import (
    PluginFatalError,
    PluginStartError,
    PluginStopError,
)
from consortium.framework.plugins import BasePlugin
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionAlreadyRegisteredError,
)
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginSetupError,
    PluginStopTimeoutError,
    PluginTeardownError,
)
from consortium.framework.signal_exceptions.plugins_signal_exceptions import (
    PluginSetupError as PluginSetupSignalError,
    PluginStopError as PluginStopSignalError,
    PluginTeardownError as PluginTeardownSignalError,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.conftest import (
    make_app_service,
    with_extension_timeouts,
)
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]

# A real extensions service with the plugin kind, loading and unloading plugins defined
# here. Each plugin records the hooks it ran; a hook can be made to fail by giving it an
# exception, or to never return.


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
        if self._failures.get("on_running") == "hang":
            await asyncio.Event().wait()
        await self.stop_event.wait()

    async def on_stopped(self):
        await self._run("on_stopped")

    async def on_cancelled(self):
        await self._run("on_cancelled")


@pytest.fixture
def registry(extension_timeouts):
    app_service = make_app_service()
    kind = PluginKind(extension_timeouts=extension_timeouts)
    return SimpleNamespace(
        kind=kind,
        service=ExtensionsService(
            kinds=[kind],
            registry=ExtensionRegistry(),
            release_service=ReleaseService(
                release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
            ),
            paths_service=make_mock_paths_service(),
            app_service=app_service,
            get_extension_services=MagicMock(),
            extensions_directory=_CONSORTIUM_ROOT,
            extension_timeouts=extension_timeouts,
        ),
    )


def _loaded(registry) -> list[_Plugin]:
    return registry.service.get_extensions(registry.kind)


async def _load(registry, plugin):
    return await registry.service.load_extension(
        loaded=plugin, kind=registry.kind, timeout=1
    )


async def _unload(registry, plugin, **context):
    await registry.service.unload_extension(
        label=plugin.label, **({"timeout": 0.2, "force": False} | context)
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
    assert _loaded(registry) == [plugin]
    assert registry.service.get_extension_by_label(plugin.label) is plugin


async def test_a_plugin_id_is_validated_before_setup(registry):
    existing = await _load(registry, _Plugin())
    duplicate = _Plugin()
    duplicate.plugin_id = existing.plugin_id

    with pytest.raises(ExtensionAlreadyRegisteredError):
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

    with pytest.raises(PluginSetupError) as refused:
        await _load(registry, plugin)

    # The message names the failure and carries the cause.
    assert "while the plugin was setting up" in refused.value.message
    assert str(error) in refused.value.message

    assert plugin.calls == ["on_setup"]
    assert _loaded(registry) == []


async def test_a_plugin_whose_autostart_times_out_stays_loaded_and_is_not_torn_down(
    registry,
):
    plugin = _Plugin(autostart=True, on_started="hang")

    with pytest.raises(PluginStartError, match="0.05 seconds"):
        await registry.service.load_extension(
            loaded=plugin, kind=registry.kind, timeout=0.05
        )

    # The failed start does not undo the load: the plugin is still registered, and
    # can be started again or unloaded.
    assert plugin.calls == ["on_setup", "on_started"]
    assert _loaded(registry) == [plugin]
    assert plugin.status.state == State.INITIALIZED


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
    assert _loaded(registry) == []


@pytest.mark.parametrize(
    "error",
    [PluginTeardownSignalError(message="refused"), RuntimeError("teardown failed")],
    ids=["signal", "unhandled"],
)
async def test_a_teardown_failure_keeps_the_plugin_unless_forced(registry, error):
    plugin = await _load(registry, _Plugin(on_teardown=error))

    with pytest.raises(PluginTeardownError):
        await _unload(registry, plugin)
    assert _loaded(registry) == [plugin]

    await _unload(registry, plugin, force=True)
    assert _loaded(registry) == []


# A failed stop leaves the plugin RUNNING (a signalled refusal, or on_stopped hung past
# the timeout, which cancels the stop) or FATAL (on_stopped raised). Unforced, the plugin
# stays loaded and, unless FATAL, running; forced, it is cancelled when it is still
# RUNNING and unloaded in every case, even when cancelling it fails too.
@pytest.mark.parametrize(
    ("on_stopped", "on_cancelled", "cancelled", "refusal"),
    [
        (PluginStopSignalError(message="refused"), None, True, PluginStopError),
        (
            PluginStopSignalError(message="refused"),
            RuntimeError("cancel failed"),
            True,
            PluginStopError,
        ),
        ("hang", None, True, PluginStopTimeoutError),
        (RuntimeError("stop failed"), None, False, PluginFatalError),
    ],
    ids=["refused", "refused, cancel fails", "hangs", "raises"],
)
async def test_a_plugin_that_fails_to_stop_is_only_unloaded_when_forced(
    registry, on_stopped, on_cancelled, cancelled, refusal
):
    failures = {"on_stopped": on_stopped}
    if on_cancelled is not None:
        failures["on_cancelled"] = on_cancelled
    plugin = await _running(registry, _Plugin(autostart=True, **failures))

    with pytest.raises(refusal):
        await _unload(registry, plugin, timeout=0.05)
    assert _loaded(registry) == [plugin]
    if not isinstance(on_stopped, RuntimeError):
        # A refused or timed-out stop is not committed: the plugin is still running,
        # not stranded in STOPPING, and can be stopped or cancelled again.
        assert plugin.status.state == State.RUNNING

    plugin.calls.clear()
    await _unload(registry, plugin, force=True, timeout=0.05)

    assert ("on_cancelled" in plugin.calls) is cancelled
    assert _loaded(registry) == []


# Shutdown never tears a plugin down while it still runs: one that refuses to stop, or
# whose on_stopped hangs, is cancelled; one whose run goes on after its stop was
# committed (its on_running ignores stop_event) has that run cancelled.
@pytest.mark.parametrize(
    ("on_stopped", "expected_state"),
    [
        (PluginStopSignalError(message="refused"), State.CANCELLED),
        ("hang", State.CANCELLED),
        (None, State.STOPPED),
    ],
    ids=["refused", "hangs", "run-goes-on"],
)
@with_extension_timeouts(shutdown=0.05)
async def test_shutdown_cancels_a_plugin_that_does_not_stop(
    registry, on_stopped, expected_state
):
    failures = (
        {"on_running": "hang"} if on_stopped is None else {"on_stopped": on_stopped}
    )
    plugin = await _running(registry, _Plugin(autostart=True, **failures))

    async with asyncio.timeout(2):
        await registry.service.shutdown_framework_extensions()

    assert plugin.status.state == expected_state
    # Its run is over before it is torn down.
    assert plugin._runtime_loop_task is None
    assert "on_teardown" in plugin.calls
    assert _loaded(registry) == []
