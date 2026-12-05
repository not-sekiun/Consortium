import pathlib
import uuid
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from packaging.requirements import Requirement

from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentDependencyNotFoundError,
    IncompatibleComponentDependencyVersionError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    DuplicatePluginLabelError,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.services.server_config_service import ServerConfigService
from tests.services_tests.mocks.paths_service import make_mock_paths_service
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin

_HERE = pathlib.Path(__file__).parent
_MOCK_PLUGINS = _HERE / "mocks" / "plugins"
_CONSORTIUM_ROOT = _HERE.parent.parent
_RELEASE_JSON = _CONSORTIUM_ROOT / "data" / "release.json"


@pytest.fixture(scope="module")
def release_service():
    return ReleaseService(release_json_file=_RELEASE_JSON)


@pytest.fixture(scope="module")
def plugins_service(release_service):
    return PluginsService(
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
        release_service=release_service,
        paths_service=make_mock_paths_service(
            plugins_directory=_MOCK_PLUGINS,
            consortium_root=_CONSORTIUM_ROOT,
        ),
        get_component_services=MagicMock(),
    )


@pytest.fixture
def plugins_service_with_mock_registry(release_service):
    svc = PluginsService(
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
        release_service=release_service,
        paths_service=make_mock_paths_service(
            plugins_directory=_MOCK_PLUGINS,
            consortium_root=_CONSORTIUM_ROOT,
        ),
        get_component_services=MagicMock(),
    )
    mock_registry = MagicMock()
    mock_registry.get_all_components.return_value = []
    svc._plugin_registry_service = mock_registry
    return svc, mock_registry


# --- __str__ / __repr__ ---


def test_str(plugins_service):
    assert str(plugins_service) == "Plugins Service"


def test_repr(plugins_service):
    assert repr(plugins_service) == "PluginsService()"


# --- get_plugin_from_directory ---


def test_get_plugin_from_folder_enabled(plugins_service):
    plugin = plugins_service.get_plugin_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_valid"
    )
    assert plugin is not None
    assert plugin.label == "consortium.tests.services.mock_plugin_valid"


def test_get_plugin_from_folder_disabled_returns_none(plugins_service):
    result = plugins_service.get_plugin_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_disabled"
    )
    assert result is None


def test_get_plugin_from_folder_disabled_with_flag_loads(plugins_service):
    result = plugins_service.get_plugin_from_directory(
        directory=_MOCK_PLUGINS / "mock_plugin_disabled",
        ignore_enabled_flag=True,
    )
    assert result is not None


# --- get_all_plugins_from_directory ---


def test_get_plugins_from_directories(plugins_service):
    retrieved, skipped, errored = plugins_service.get_all_plugins_from_directory(
        directory=_MOCK_PLUGINS
    )
    assert isinstance(retrieved, list)
    assert isinstance(skipped, list)
    assert isinstance(errored, list)
    labels = [p.label for p in retrieved]
    assert "consortium.tests.services.mock_plugin_valid" in labels


# --- register_plugin ---


def test_register_plugin_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    svc.register_plugin(plugin=mock_plugin)
    registry.register_component.assert_called_once_with(component=mock_plugin)


# --- register_plugin_from_directory ---


def test_register_plugin_from_folder_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    folder = pathlib.Path("/tmp/some_plugin")
    mock_plugin = MagicMock()
    registry.register_component_from_directory.return_value = mock_plugin
    result = svc.register_plugin_from_directory(directory=folder)
    registry.register_component_from_directory.assert_called_once_with(
        directory=folder,
        ignore_enabled_component_flag=False,
    )
    assert result == mock_plugin


# --- load_plugin ---


@pytest.mark.anyio
@pytest.mark.parametrize(
    "conflict", ["label", "missing_dependency", "incompatible_dependency"]
)
async def test_load_plugin_validates_before_setup(
    plugins_service, conflict, monkeypatch
):
    registry = plugins_service._plugin_registry_service
    monkeypatch.setattr(registry, "_components", {})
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


@pytest.mark.anyio
async def test_load_plugin_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    registry.load_component = AsyncMock(return_value=mock_plugin)
    result = await svc.load_plugin(plugin=mock_plugin)
    registry.load_component.assert_called_once_with(
        component=mock_plugin,
        context={"timeout": 5},
    )
    assert result == mock_plugin


# --- load_plugin_from_directory ---


@pytest.mark.anyio
async def test_load_plugin_from_folder_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    folder = pathlib.Path("/tmp/some_plugin")
    mock_plugin = MagicMock()
    registry.load_component_from_directory = AsyncMock(return_value=mock_plugin)
    result = await svc.load_plugin_from_directory(directory=folder)
    registry.load_component_from_directory.assert_called_once_with(
        directory=folder,
        ignore_enabled_component_flag=False,
        context={"timeout": 5},
    )
    assert result == mock_plugin


# --- unload_plugin_by_plugin_id ---


@pytest.mark.anyio
async def test_unload_plugin_by_id_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    plugin_id = uuid.uuid4()
    registry.unload_component_by_component_id = AsyncMock(return_value=None)
    await svc.unload_plugin_by_plugin_id(
        plugin_id=plugin_id, timeout=10, force_unload=True
    )
    registry.unload_component_by_component_id.assert_called_once_with(
        component_id=plugin_id,
        context={"timeout": 10, "force_unload": True, "logger": svc._logger},
    )


# --- reload_plugin_by_plugin_id ---


@pytest.mark.anyio
async def test_reload_plugin_by_id_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    plugin_id = uuid.uuid4()
    mock_plugin = MagicMock()
    registry.reload_component_by_component_id = AsyncMock(return_value=mock_plugin)
    result = await svc.reload_plugin_by_plugin_id(plugin_id=plugin_id)
    registry.reload_component_by_component_id.assert_called_once()
    assert result == mock_plugin


# --- start_plugin_by_plugin_id ---


@pytest.mark.anyio
async def test_start_plugin_by_id(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    mock_plugin.start = AsyncMock()
    plugin_id = uuid.uuid4()
    registry.get_component_by_component_id.return_value = mock_plugin
    await svc.start_plugin_by_plugin_id(plugin_id=plugin_id)
    mock_plugin.start.assert_called_once()


# --- stop_plugin_by_plugin_id ---


@pytest.mark.anyio
async def test_stop_plugin_by_id(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    mock_plugin.stop = AsyncMock()
    plugin_id = uuid.uuid4()
    registry.get_component_by_component_id.return_value = mock_plugin
    await svc.stop_plugin_by_plugin_id(plugin_id=plugin_id)
    mock_plugin.stop.assert_called_once()


# --- cancel_plugin_by_plugin_id ---


@pytest.mark.anyio
async def test_cancel_plugin_by_id(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    mock_plugin.cancel = AsyncMock()
    plugin_id = uuid.uuid4()
    registry.get_component_by_component_id.return_value = mock_plugin
    await svc.cancel_plugin_by_plugin_id(plugin_id=plugin_id)
    mock_plugin.cancel.assert_called_once()


# --- get_plugin_by_plugin_id ---


def test_get_plugin_by_id_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugin = MagicMock()
    plugin_id = uuid.uuid4()
    registry.get_component_by_component_id.return_value = mock_plugin
    result = svc.get_plugin_by_plugin_id(plugin_id=plugin_id)
    registry.get_component_by_component_id.assert_called_once_with(
        component_id=plugin_id
    )
    assert result == mock_plugin


# --- get_plugins_by_label ---


def test_get_plugins_by_label_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugins = [MagicMock()]
    registry.get_components_by_label.return_value = mock_plugins
    result = svc.get_plugins_by_label(label="some.label")
    registry.get_components_by_label.assert_called_once_with(label="some.label")
    assert result == mock_plugins


# --- get_all_plugins ---


def test_get_all_plugins_delegates(plugins_service_with_mock_registry):
    svc, registry = plugins_service_with_mock_registry
    mock_plugins = [MagicMock(), MagicMock()]
    registry.get_all_components.return_value = mock_plugins
    result = svc.get_all_plugins()
    assert result == mock_plugins


# --- load_framework_plugins ---


@pytest.mark.anyio
async def test_load_framework_plugins_loads_from_directory(
    plugins_service_with_mock_registry,
):
    svc, registry = plugins_service_with_mock_registry
    # Provide mock resolved order so registration is attempted.
    mock_plugin = MagicMock()
    mock_plugin.autostart = False
    svc._plugin_loader_service = MagicMock()
    svc._plugin_loader_service.resolve_component_load_order.return_value = (
        [mock_plugin],
        [],
    )
    svc.get_all_plugins_from_directory = MagicMock(return_value=([], [], []))
    svc.get_all_plugins = MagicMock(return_value=[])
    svc.load_plugin = AsyncMock(return_value=mock_plugin)
    await svc.load_framework_plugins()
    svc.load_plugin.assert_awaited_once_with(plugin=mock_plugin)


# --- reload_framework_plugins ---


@pytest.mark.anyio
async def test_reload_framework_plugins_unloads_registered_plugins(
    plugins_service_with_mock_registry,
    tmp_path,
):
    svc, registry = plugins_service_with_mock_registry
    svc._plugins_directory = tmp_path
    plugins = [MagicMock(), MagicMock()]
    registry.get_all_components.return_value = plugins
    svc.unload_plugin_by_plugin_id = AsyncMock()

    await svc.reload_framework_plugins(force_reload=True, timeout=10)

    svc.unload_plugin_by_plugin_id.assert_has_awaits(
        [
            call(
                plugin_id=plugin.plugin_id,
                force_unload=True,
                timeout=10,
            )
            for plugin in plugins
        ],
        any_order=True,
    )


@pytest.mark.anyio
async def test_reload_framework_plugins_skips_a_plugin_that_failed_to_unload(
    plugins_service_with_mock_registry,
    tmp_path,
):
    # The dedup compares the loaded plugin's root_directory against the manifest's
    # directory. root_directory is the entry point module's folder, which is the
    # manifest folder itself in the normal layout, so a still-loaded plugin has to be
    # recognised and not loaded a second time.
    svc, registry = plugins_service_with_mock_registry
    svc._plugins_directory = tmp_path
    plugin_directory = tmp_path / "stuck_plugin"
    plugin_directory.mkdir()
    (plugin_directory / "manifest.json").write_text("{}", encoding="utf-8")

    stuck_plugin = MagicMock()
    stuck_plugin.root_directory = plugin_directory
    registry.get_all_components.return_value = [stuck_plugin]
    svc.unload_plugin_by_plugin_id = AsyncMock()
    svc.load_plugin_from_directory = AsyncMock()

    await svc.reload_framework_plugins(force_reload=False, timeout=10)

    svc.load_plugin_from_directory.assert_not_awaited()


@pytest.mark.anyio
async def test_reload_framework_plugins_skips_a_plugin_whose_entry_point_is_nested(
    plugins_service_with_mock_registry,
    tmp_path,
):
    # A plugin whose entry point lives in a subpackage has a root_directory below the
    # manifest directory; it is still the same plugin and must also be skipped.
    svc, registry = plugins_service_with_mock_registry
    svc._plugins_directory = tmp_path
    plugin_directory = tmp_path / "nested_plugin"
    (plugin_directory / "inner").mkdir(parents=True)
    (plugin_directory / "manifest.json").write_text("{}", encoding="utf-8")

    stuck_plugin = MagicMock()
    stuck_plugin.root_directory = plugin_directory / "inner"
    registry.get_all_components.return_value = [stuck_plugin]
    svc.unload_plugin_by_plugin_id = AsyncMock()
    svc.load_plugin_from_directory = AsyncMock()

    await svc.reload_framework_plugins(force_reload=False, timeout=10)

    svc.load_plugin_from_directory.assert_not_awaited()


@pytest.mark.anyio
async def test_reload_framework_plugins_loads_a_plugin_that_unloaded_cleanly(
    plugins_service_with_mock_registry,
    tmp_path,
):
    svc, registry = plugins_service_with_mock_registry
    svc._plugins_directory = tmp_path
    plugin_directory = tmp_path / "clean_plugin"
    plugin_directory.mkdir()
    (plugin_directory / "manifest.json").write_text("{}", encoding="utf-8")

    registry.get_all_components.return_value = []
    svc.unload_plugin_by_plugin_id = AsyncMock()
    svc.load_plugin_from_directory = AsyncMock()

    await svc.reload_framework_plugins(force_reload=False, timeout=10)

    svc.load_plugin_from_directory.assert_awaited_once_with(
        directory=plugin_directory,
        ignore_enabled_flag=False,
    )
