import graphlib
import json
import pathlib
from unittest.mock import MagicMock

import packaging.requirements as requirements
import packaging.version as pv
import pytest

from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentDependencyNotFoundError,
    ComponentEntryPointModuleNotFoundError,
    ComponentInterfaceError,
    ComponentManifestFileNotFoundError,
    ComponentSymbolNotFoundError,
    IncompatibleComponentDependencyVersionError,
    IncompatibleComponentFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalComponentError,
    InvalidComponentManifestFileJSONError,
    InvalidComponentManifestFileSchemaError,
    InvalidComponentPyProjectFileDependencyError,
    InvalidComponentPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.component_loader_services.event_hook_loader_service import (
    EventHookLoaderService,
)
from consortium.server.services.component_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.server_config_service import ServerConfigService
from tests.services_tests.mocks.paths_service import make_mock_paths_service

_HERE = pathlib.Path(__file__).parent
_MOCK_PLUGINS = _HERE / "mocks" / "plugins"
_MOCK_EVENT_HOOKS = _HERE / "mocks" / "event_hooks"
_CONSORTIUM_ROOT = _HERE.parent.parent


@pytest.fixture(scope="module")
def mock_release_service():
    svc = MagicMock()
    svc.release.version = "0.1.0"
    return svc


@pytest.fixture(scope="module")
def plugin_loader(mock_release_service):
    return PluginLoaderService(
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
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_component_services=MagicMock(),
    )


@pytest.fixture(scope="module")
def event_hook_loader(mock_release_service):
    return EventHookLoaderService(
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_component_services=MagicMock(),
    )


# --- Valid loading ---


def test_valid_plugin_loads(plugin_loader):
    plugin = plugin_loader.get_component_from_directory(
        _MOCK_PLUGINS / "mock_plugin_valid"
    )
    assert plugin is not None
    assert plugin.label == "consortium.tests.services.mock_plugin_valid"


def test_disabled_plugin_returns_none(plugin_loader):
    result = plugin_loader.get_component_from_directory(
        _MOCK_PLUGINS / "mock_plugin_disabled"
    )
    assert result is None


def test_disabled_plugin_with_ignore_flag_loads(plugin_loader):
    result = plugin_loader.get_component_from_directory(
        _MOCK_PLUGINS / "mock_plugin_disabled",
        ignore_enabled_component_flag=True,
    )
    assert result is not None


# --- Manifest errors ---


def test_missing_manifest_raises(plugin_loader, tmp_path):
    with pytest.raises(ComponentManifestFileNotFoundError):
        plugin_loader.get_component_from_directory(tmp_path)


def test_bad_json_manifest_raises(plugin_loader):
    with pytest.raises(InvalidComponentManifestFileJSONError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_json"
        )


def test_bad_schema_manifest_raises(plugin_loader):
    with pytest.raises(InvalidComponentManifestFileSchemaError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_schema"
        )


def test_bad_entry_point_format_raises(plugin_loader):
    # Entry point without colon triggers schema error from the format check.
    with pytest.raises(InvalidComponentManifestFileSchemaError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_entry_point"
        )


@pytest.mark.parametrize(
    "entry_point",
    [
        "/abs/path/mod:Sym",  # absolute path escapes the component dir
        "a..b:Sym",  # empty dotted part is not an identifier
        "a-b:Sym",  # hyphen is not an identifier
        "a/b:Sym",  # path separator is not an identifier
        "mod:Sym-bol",  # symbol is not an identifier
    ],
)
def test_non_identifier_entry_point_rejected(plugin_loader, tmp_path, entry_point):
    # The module path becomes a filesystem path under the component dir, so a part that
    # is not a plain identifier is rejected before it can escape that directory.
    (tmp_path / "manifest.json").write_text(
        json.dumps({"entry_point": entry_point, "enabled": True}),
        encoding="utf-8",
    )
    with pytest.raises(InvalidComponentManifestFileSchemaError):
        plugin_loader.get_component_from_directory(directory=tmp_path)


# --- pyproject.toml errors ---


def test_bad_toml_raises(plugin_loader):
    with pytest.raises(InvalidComponentPyProjectFileTOMLError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_toml"
        )


def test_missing_dep_raises(plugin_loader):
    with pytest.raises(ThirdPartyDependencyNotFoundError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_missing_dep"
        )


def test_incompatible_dep_raises(plugin_loader):
    with pytest.raises(IncompatibleThirdPartyDependencyVersionError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_incompatible_dep"
        )


def test_bad_dep_format_raises(plugin_loader):
    with pytest.raises(InvalidComponentPyProjectFileDependencyError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_dep_format"
        )


# --- Module / symbol / interface errors ---


def test_no_module_raises(plugin_loader):
    with pytest.raises(ComponentEntryPointModuleNotFoundError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_no_module"
        )


def test_bad_symbol_raises(plugin_loader):
    with pytest.raises(ComponentSymbolNotFoundError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_symbol"
        )


def test_bad_interface_raises(plugin_loader):
    with pytest.raises(ComponentInterfaceError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_interface"
        )


def test_bad_framework_version_raises(plugin_loader):
    with pytest.raises(IncompatibleComponentFrameworkVersionError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_bad_version"
        )


def test_import_error_raises_internal_error(plugin_loader):
    with pytest.raises(InternalComponentError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_import_error"
        )


def test_init_error_raises_internal_error(plugin_loader):
    with pytest.raises(InternalComponentError):
        plugin_loader.get_component_from_directory(
            _MOCK_PLUGINS / "mock_plugin_init_error"
        )


# --- Directory scanning ---


def test_scan_directory_classifies_results(plugin_loader):
    retrieved, skipped, errored = plugin_loader.get_all_components_from_directory(
        _MOCK_PLUGINS
    )
    # At minimum the valid plugin should be loaded successfully.
    labels = [p.label for p in retrieved]
    assert "consortium.tests.services.mock_plugin_valid" in labels
    # Disabled plugin should be skipped.
    assert len(skipped) > 0
    # Bad manifest/module entries should be errored.
    assert len(errored) > 0


def test_scan_directory_ignore_enabled(plugin_loader):
    retrieved, skipped, _ = plugin_loader.get_all_components_from_directory(
        _MOCK_PLUGINS,
        ignore_enabled_component_flag=True,
    )
    labels = [p.label for p in retrieved]
    assert "consortium.tests.services.mock_plugin_disabled" in labels
    assert len(skipped) == 0


def test_scan_directory_contains_unexpected_error_per_component(
    mock_release_service, monkeypatch
):
    # An unexpected error from one component is contained to that component instead of
    # aborting the whole batch scan.
    loader = PluginLoaderService(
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
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_component_services=MagicMock(),
    )
    target = _MOCK_PLUGINS / "mock_plugin_valid"

    def flaky(directory, ignore_enabled_component_flag=False):
        if directory == target:
            raise TypeError("unexpected loader failure")
        return None

    monkeypatch.setattr(loader, "get_component_from_directory", flaky)

    retrieved, _, errored = loader.get_all_components_from_directory(_MOCK_PLUGINS)

    assert retrieved == []
    errored_dirs = [directory for directory, _ in errored]
    assert target in errored_dirs
    assert all(isinstance(exc, InternalComponentError) for _, exc in errored)


# --- Event hook loader ---


def test_valid_event_hook_loads(event_hook_loader):
    event_hook = event_hook_loader.get_component_from_directory(
        _MOCK_EVENT_HOOKS / "mock_event_hook_valid"
    )
    assert event_hook is not None
    assert event_hook.label == "consortium.tests.services.mock_event_hook_valid"


def test_disabled_event_hook_returns_none(event_hook_loader):
    result = event_hook_loader.get_component_from_directory(
        _MOCK_EVENT_HOOKS / "mock_event_hook_disabled"
    )
    assert result is None


# --- resolve_component_load_order ---


def test_resolve_order_no_deps(plugin_loader):
    comp = MagicMock()
    comp.label = "comp_a"
    comp.component_dependencies = set()

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp], already_loaded_components=[]
    )
    assert len(ordered) == 1
    assert ordered[0].label == "comp_a"
    assert skipped == []


def test_resolve_order_deps_ordered_before_dependents(plugin_loader):
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.component_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.component_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp_b, comp_a], already_loaded_components=[]
    )
    assert len(ordered) == 2
    assert ordered[0].label == "comp_a"
    assert ordered[1].label == "comp_b"
    assert skipped == []


def test_resolve_order_missing_dep_skipped(plugin_loader):
    comp = MagicMock()
    comp.label = "comp_a"
    comp.component_dependencies = {requirements.Requirement("ghost_dep")}

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp], already_loaded_components=[]
    )
    assert ordered == []
    assert len(skipped) == 1
    _, err = skipped[0]
    assert isinstance(err, ComponentDependencyNotFoundError)


def test_resolve_order_incompatible_dep_version_skipped(plugin_loader):
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.component_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.component_dependencies = {requirements.Requirement("comp_a>=999.0.0")}

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp_a, comp_b], already_loaded_components=[]
    )
    ordered_labels = {c.label for c in ordered}
    skipped_labels = {c.label for c, _ in skipped}
    assert "comp_a" in ordered_labels
    assert "comp_b" in skipped_labels
    _, err = next((c, e) for c, e in skipped if c.label == "comp_b")
    assert isinstance(err, IncompatibleComponentDependencyVersionError)


def test_resolve_order_dependent_on_skipped_is_also_skipped(plugin_loader):
    # comp_a has missing dep -> skipped
    # comp_b depends on comp_a -> also skipped
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.component_dependencies = {requirements.Requirement("no_such_dep")}

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.component_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp_a, comp_b], already_loaded_components=[]
    )
    skipped_labels = {c.label for c, _ in skipped}
    assert "comp_a" in skipped_labels
    assert "comp_b" in skipped_labels


def test_resolve_order_already_loaded_satisfies_dep(plugin_loader):
    already = MagicMock()
    already.label = "comp_a"
    already.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.component_dependencies = {requirements.Requirement("comp_a>=1.0.0")}

    ordered, skipped = plugin_loader.resolve_component_load_order(
        components=[comp_b], already_loaded_components=[already]
    )
    assert len(ordered) == 1
    assert ordered[0].label == "comp_b"
    assert skipped == []


def test_resolve_order_cycle_raises(plugin_loader):
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.component_dependencies = {requirements.Requirement("comp_b")}

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.component_dependencies = {requirements.Requirement("comp_a")}

    with pytest.raises(graphlib.CycleError):
        plugin_loader.resolve_component_load_order(
            components=[comp_a, comp_b], already_loaded_components=[]
        )
