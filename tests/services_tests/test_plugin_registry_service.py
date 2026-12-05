import pathlib
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from consortium.framework._core.components.component_status import State
from consortium.framework.signal_exceptions.plugins_signal_exceptions import (
    PluginSetupError as PluginSetupSignalError,
    PluginTeardownError as PluginTeardownSignalError,
)
from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentAlreadyRegisteredError,
    ComponentDependencyNotFoundError,
    DuplicateComponentLabelError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    PluginSetupError,
    PluginStopTimeoutError,
    PluginTeardownError,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.component_loader_services.component_loader_service import (
    ComponentLoadingExceptions,
)
from consortium.server.services.component_registry_services.plugin_registry_service import (
    PluginRegistryService,
)
from consortium.server.services.server_config_service import ServerConfigService


def _closing_side_effect(exc: Exception):
    # asyncio.wait_for is mocked wholesale in the tests below, so the coroutine passed
    # to it (e.g. _stop_plugin()) is never awaited by the real implementation. Closing
    # it here avoids a "coroutine was never awaited" RuntimeWarning surfacing later,
    # attached to an unrelated test, when it gets garbage collected.
    def _side_effect(coro, *args, **kwargs):
        coro.close()
        raise exc

    return _side_effect


def _make_mock_loader():
    loader = MagicMock()
    loader.validate_component_component_dependencies.return_value = True
    loader.get_component_from_directory.return_value = None
    loader.get_all_components_from_directory.return_value = (
        [],
        [],
        [],
    )
    loader._component_exceptions = ComponentLoadingExceptions()
    return loader


def _make_plugin(autostart=False, state=State.STOPPED):
    plugin = MagicMock()
    plugin.plugin_id = uuid.uuid4()
    plugin.root_directory = pathlib.Path("/tmp/mock_plugin")
    plugin.label = "test.plugin"
    plugin.autostart = autostart
    plugin.status = MagicMock()
    plugin.status.state = state
    plugin.on_setup = AsyncMock()
    plugin.on_teardown = AsyncMock()
    plugin.start = AsyncMock()
    plugin.stop = AsyncMock()
    plugin.cancel = AsyncMock()
    plugin.stop_event = MagicMock()
    plugin.stop_event.wait = AsyncMock()
    plugin.component_dependencies = set()
    plugin.__str__ = MagicMock(return_value="MockPlugin")
    return plugin


@pytest.fixture
def registry():
    return PluginRegistryService(
        app_service=AppService(
            server_config_service=ServerConfigService(
                server_config=ServerConfigModel(
                    local_host="127.0.0.1",
                    local_port=0,
                    remote_host_whitelist=[],
                    remote_host_blacklist=[],
                    server_header=None,
                )
            )
        ),
        plugin_store_service=MagicMock(),
        component_loader_service=_make_mock_loader(),
        component_framework_directory=pathlib.Path("/tmp"),
    )


# --- Accessors ---


def test_get_component_id(registry):
    plugin = _make_plugin()
    assert registry._get_component_id(plugin) == plugin.plugin_id


# --- _component_load_procedure ---


@pytest.mark.anyio
@pytest.mark.parametrize("conflict", ["id", "label", "dependency"])
async def test_load_component_validates_before_setup(registry, conflict):
    existing = _make_plugin()
    registry.register_component(component=existing)
    plugin = _make_plugin()
    if conflict == "id":
        plugin.plugin_id = existing.plugin_id
        expected_error = ComponentAlreadyRegisteredError
    elif conflict == "label":
        expected_error = DuplicateComponentLabelError
    else:
        plugin.label = "test.dependent_plugin"
        expected_error = ComponentDependencyNotFoundError
        registry._component_loader_service.validate_component_component_dependencies.side_effect = ComponentDependencyNotFoundError(
            component_str=str(plugin), missing_dependency="test.missing_plugin"
        )

    with pytest.raises(expected_error):
        await registry.load_component(component=plugin, context={"timeout": 5})

    plugin.on_setup.assert_not_awaited()
    plugin.start.assert_not_awaited()
    assert registry.get_all_components() == [existing]


@pytest.mark.anyio
async def test_load_procedure_no_autostart_runs_setup_and_skips_start(registry):
    plugin = _make_plugin(autostart=False)
    result = await registry._component_load_procedure(plugin, {"timeout": 5})
    plugin.on_setup.assert_awaited_once()
    plugin.start.assert_not_called()
    assert result is plugin


@pytest.mark.anyio
async def test_load_procedure_autostart_runs_setup_before_start(registry):
    call_order = []
    plugin = _make_plugin(autostart=True)
    plugin.on_setup = AsyncMock(side_effect=lambda: call_order.append("on_setup"))
    plugin.start = AsyncMock(side_effect=lambda: call_order.append("start"))
    result = await registry._component_load_procedure(plugin, {"timeout": 5})
    assert call_order == ["on_setup", "start"]
    assert result is plugin


@pytest.mark.anyio
@pytest.mark.parametrize(
    "setup_exc",
    [
        PluginSetupSignalError(message="bad config"),
        RuntimeError("unexpected setup failure"),
    ],
)
async def test_load_procedure_setup_error_aborts_without_start_or_teardown(
    registry, setup_exc
):
    plugin = _make_plugin(autostart=True)
    plugin.on_setup = AsyncMock(side_effect=setup_exc)
    with pytest.raises(PluginSetupError):
        await registry._component_load_procedure(plugin, {"timeout": 5})
    plugin.start.assert_not_called()
    plugin.on_teardown.assert_not_called()


@pytest.mark.anyio
async def test_load_procedure_autostart_failure_rolls_back_with_teardown(registry):
    plugin = _make_plugin(autostart=True)
    plugin.start = AsyncMock(side_effect=RuntimeError("start boom"))
    with pytest.raises(RuntimeError, match="start boom"):
        await registry._component_load_procedure(plugin, {"timeout": 5})
    plugin.on_setup.assert_awaited_once()
    plugin.on_teardown.assert_awaited_once()


# --- _component_unload_procedure ---


@pytest.mark.anyio
async def test_unload_procedure_not_running_skips_stop_and_runs_teardown(registry):
    plugin = _make_plugin(state=State.STOPPED)
    result = await registry._component_unload_procedure(
        plugin, {"timeout": 5, "force_unload": False, "logger": MagicMock()}
    )
    plugin.stop.assert_not_called()
    plugin.on_teardown.assert_awaited_once()
    assert result is plugin


@pytest.mark.anyio
async def test_unload_procedure_running_plugin_stopped_then_torn_down(registry):
    call_order = []
    plugin = _make_plugin(state=State.RUNNING)

    async def _stop_effect():
        call_order.append("stop")
        plugin.status.state = State.STOPPED

    plugin.stop.side_effect = _stop_effect
    plugin.on_teardown = AsyncMock(side_effect=lambda: call_order.append("on_teardown"))

    result = await registry._component_unload_procedure(
        plugin, {"timeout": 5, "force_unload": False, "logger": MagicMock()}
    )
    assert call_order == ["stop", "on_teardown"]
    assert result is plugin


@pytest.mark.anyio
@pytest.mark.parametrize(
    "teardown_exc",
    [
        PluginTeardownSignalError(message="teardown refused"),
        RuntimeError("teardown exploded"),
    ],
)
async def test_unload_procedure_teardown_error_respects_force_unload(
    registry, teardown_exc
):
    plugin = _make_plugin(state=State.STOPPED)
    plugin.on_teardown = AsyncMock(side_effect=teardown_exc)
    with pytest.raises(PluginTeardownError):
        await registry._component_unload_procedure(
            plugin, {"timeout": 5, "force_unload": False, "logger": MagicMock()}
        )

    mock_logger = MagicMock()
    result = await registry._component_unload_procedure(
        plugin, {"timeout": 5, "force_unload": True, "logger": mock_logger}
    )
    mock_logger.opt.return_value.error.assert_called_once()
    assert result is plugin


@pytest.mark.anyio
async def test_unload_procedure_timeout_no_force_raises(registry):
    plugin = _make_plugin(state=State.RUNNING)
    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_closing_side_effect(TimeoutError()),
    ):
        with pytest.raises(PluginStopTimeoutError):
            await registry._component_unload_procedure(
                plugin, {"timeout": 5, "force_unload": False, "logger": MagicMock()}
            )


@pytest.mark.anyio
async def test_unload_procedure_timeout_force_cancels(registry):
    plugin = _make_plugin(state=State.RUNNING)
    mock_logger = MagicMock()
    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_closing_side_effect(TimeoutError()),
    ):
        result = await registry._component_unload_procedure(
            plugin, {"timeout": 5, "force_unload": True, "logger": mock_logger}
        )
    plugin.cancel.assert_called_once()
    mock_logger.warning.assert_called_once()
    assert result is plugin


@pytest.mark.anyio
async def test_unload_procedure_exception_no_force_reraises(registry):
    plugin = _make_plugin(state=State.RUNNING)
    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_closing_side_effect(RuntimeError("unexpected")),
    ):
        with pytest.raises(RuntimeError, match="unexpected"):
            await registry._component_unload_procedure(
                plugin, {"timeout": 5, "force_unload": False, "logger": MagicMock()}
            )


@pytest.mark.anyio
async def test_unload_procedure_exception_force_cancels(registry):
    plugin = _make_plugin(state=State.RUNNING)
    mock_logger = MagicMock()
    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_closing_side_effect(RuntimeError("unexpected")),
    ):
        result = await registry._component_unload_procedure(
            plugin, {"timeout": 5, "force_unload": True, "logger": mock_logger}
        )
    plugin.cancel.assert_called_once()
    mock_logger.error.assert_called_once()
    assert result is plugin


# REGRESSION: the forced unload used to call cancel() unconditionally. cancel() only
# accepts a RUNNING component, and the states a failed stop actually leaves behind are
# STOPPING (the stop hung inside `on_stopped` and timed out) and FATAL (the stop raised an
# unhandled exception). Both raised PluginNotRunningError straight back out of the
# handler, so `force_unload=True` failed in exactly the situations it exists for.
@pytest.mark.parametrize(
    ("state", "raised_exception"),
    [
        (State.STOPPING, TimeoutError()),
        (State.FATAL, RuntimeError("unexpected")),
    ],
)
@pytest.mark.anyio
async def test_unload_procedure_force_skips_cancel_for_an_uncancellable_plugin(
    registry,
    state: State,
    raised_exception: Exception,
):
    plugin = _make_plugin(state=State.RUNNING)

    def _fail_and_leave_plugin_in(coro, *args, **kwargs):
        coro.close()
        plugin.status.state = state
        raise raised_exception

    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_fail_and_leave_plugin_in,
    ):
        result = await registry._component_unload_procedure(
            plugin, {"timeout": 5, "force_unload": True, "logger": MagicMock()}
        )

    plugin.cancel.assert_not_called()
    assert result is plugin


# A plugin whose `on_cancelled` hook raises takes the cancellation fatal. The forced
# unload has to survive that too, since the whole point is that the plugin comes out of
# the registry regardless.
@pytest.mark.anyio
async def test_unload_procedure_force_survives_a_failing_cancel(registry):
    plugin = _make_plugin(state=State.RUNNING)
    plugin.cancel.side_effect = RuntimeError("cancel exploded")
    mock_logger = MagicMock()

    with patch(
        "consortium.server.services.component_registry_services.plugin_registry_service.asyncio.wait_for",
        side_effect=_closing_side_effect(RuntimeError("unexpected")),
    ):
        result = await registry._component_unload_procedure(
            plugin, {"timeout": 5, "force_unload": True, "logger": mock_logger}
        )

    plugin.cancel.assert_called_once()
    assert result is plugin
