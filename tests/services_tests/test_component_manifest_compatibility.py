import json
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest

from consortium.server import server_component_dependency_syncer as syncer
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    InvalidAgentProfileManifestFileSchemaError,
)
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    InvalidEventHookManifestFileSchemaError,
)
from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    InvalidListenerProfileManifestFileSchemaError,
)
from consortium.server.exceptions.service_exceptions.plugins_service_exceptions import (
    InvalidPluginManifestFileSchemaError,
)
from consortium.server.models.component_models import ComponentManifestModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.services.app_service import AppService
from consortium.server.services.component_loader_services.agent_profile_loader_service import (
    AgentProfileLoaderService,
)
from consortium.server.services.component_loader_services.event_hook_loader_service import (
    EventHookLoaderService,
)
from consortium.server.services.component_loader_services.listener_profile_loader_service import (
    ListenerProfileLoaderService,
)
from consortium.server.services.component_loader_services.plugin_loader_service import (
    PluginLoaderService,
)
from consortium.server.services.server_config_service import ServerConfigService
from tests.services_tests.mocks.paths_service import make_mock_paths_service

_COMPONENT_CASES = [
    pytest.param(
        (
            "plugins",
            "plugin",
            PluginLoaderService,
            InvalidPluginManifestFileSchemaError,
        ),
        id="plugin",
    ),
    pytest.param(
        (
            "event_hooks",
            "event-hook",
            EventHookLoaderService,
            InvalidEventHookManifestFileSchemaError,
        ),
        id="event-hook",
    ),
    pytest.param(
        (
            "listeners",
            "listener",
            ListenerProfileLoaderService,
            InvalidListenerProfileManifestFileSchemaError,
        ),
        id="listener",
    ),
    pytest.param(
        (
            "agents",
            "agent",
            AgentProfileLoaderService,
            InvalidAgentProfileManifestFileSchemaError,
        ),
        id="agent",
    ),
]
_PUBLIC_TYPES = ["plugin", "event-hook", "listener", "agent"]
_INVALID_MANIFEST_FIELDS = [
    pytest.param({"type": "generator"}, "type", id="unknown-type"),
    pytest.param({"type": "invalid"}, "type", id="invalid-type"),
    pytest.param({"type": None}, "cannot be null", id="null-type"),
    pytest.param({"type": 123}, "type", id="integer-type"),
    pytest.param({"type": True}, "type", id="boolean-type"),
    pytest.param({"type": []}, "type", id="array-type"),
    pytest.param({"enabled": 1}, "enabled", id="integer-enabled"),
    pytest.param({"enabled": "true"}, "enabled", id="string-enabled"),
    pytest.param({"entry_point": 123}, "entry_point", id="integer-entry-point"),
    pytest.param({"entry_point": "invalid"}, "entry_point", id="bad-entry-point"),
    pytest.param({"unexpected": True}, "unexpected", id="extra-key"),
]


@pytest.fixture(params=_COMPONENT_CASES)
def component_case(request):
    return request.param


def _make_loader(loader_class, tmp_path):
    release_service = MagicMock()
    release_service.release.version = "0.1.0"
    # Plugins can own HTTP routes and persistent state, so only the plugin loader
    # needs these two services.
    plugin_only = (
        {
            "app_service": AppService(
                server_config_service=ServerConfigService(
                    server_config=ServerConfigModel(
                        local_host="127.0.0.1", local_port=0
                    )
                )
            ),
            "plugin_store_service": MagicMock(),
        }
        if loader_class is PluginLoaderService
        else {}
    )
    return loader_class(
        release_service=release_service,
        paths_service=make_mock_paths_service(consortium_root=tmp_path),
        get_component_services=MagicMock(),
        **plugin_only,
    )


@pytest.fixture
def loader(component_case, tmp_path):
    _, _, loader_class, _ = component_case
    return _make_loader(loader_class=loader_class, tmp_path=tmp_path)


@pytest.mark.parametrize("typed", [False, True], ids=["legacy", "typed"])
def test_loader_accepts_compatible_manifest(component_case, loader, tmp_path, typed):
    _, component_type, _, _ = component_case
    manifest = {"entry_point": "module:Component", "enabled": True}
    if typed:
        manifest["type"] = component_type
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    assert loader._validate_manifest_json_file(
        component_directory=tmp_path,
        manifest_file_path=manifest_path,
    ) == ComponentManifestModel.model_validate(manifest)


@pytest.mark.parametrize("type_offset", [1, 2, 3])
def test_loader_rejects_conflicting_type(component_case, loader, tmp_path, type_offset):
    _, expected_type, _, schema_error = component_case
    component_type = _PUBLIC_TYPES[
        (_PUBLIC_TYPES.index(expected_type) + type_offset) % 4
    ]
    manifest = {
        "entry_point": "module:Component",
        "enabled": True,
        "type": component_type,
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(schema_error):
        loader.get_component_from_directory(directory=tmp_path)


@pytest.mark.parametrize("fields, detail", _INVALID_MANIFEST_FIELDS)
@pytest.mark.parametrize("typed", [False, True], ids=["legacy", "typed"])
def test_loader_rejects_invalid_manifest(
    component_case, loader, tmp_path, fields, detail, typed
):
    _, component_type, _, schema_error = component_case
    manifest = {"entry_point": "module:Component", "enabled": True}
    if typed:
        manifest["type"] = component_type
    manifest.update(fields)
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(schema_error):
        loader.get_component_from_directory(directory=tmp_path)


@pytest.mark.parametrize(
    "entry_point",
    [
        "module",
        "/abs/path:Component",
        "a..b:Component",
        "a-b:Component",
        "a/b:C",
        "m:C-b",
    ],
)
def test_typed_manifest_preserves_entry_point_validation(
    component_case, loader, tmp_path, entry_point
):
    _, component_type, _, schema_error = component_case
    manifest = {"entry_point": entry_point, "enabled": True, "type": component_type}
    (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(schema_error):
        loader.get_component_from_directory(directory=tmp_path)


@pytest.mark.parametrize(
    "category, component_type, loader_class, mock_name",
    [
        ("plugins", "plugin", PluginLoaderService, "mock_plugin_valid"),
        (
            "event_hooks",
            "event-hook",
            EventHookLoaderService,
            "mock_event_hook_valid",
        ),
    ],
)
def test_typed_component_loads(
    tmp_path, monkeypatch, category, component_type, loader_class, mock_name
):
    source = pathlib.Path(__file__).parent / "mocks" / category / mock_name
    component_dir = tmp_path / f"typed_{mock_name}"
    shutil.copytree(src=source, dst=component_dir)
    manifest_path = component_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["type"] = component_type
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    loader = _make_loader(loader_class=loader_class, tmp_path=tmp_path)

    component = loader.get_component_from_directory(directory=component_dir)

    assert component is not None
    assert component.label == f"consortium.tests.services.{mock_name}"


def _write_sync_component(tmp_path, category, manifest):
    component_dir = tmp_path / "components" / category / "nested" / "component"
    component_dir.mkdir(parents=True)
    manifest_path = component_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (component_dir / "pyproject.toml").write_text(
        '[project]\nname = "test-component"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    return manifest_path, component_dir.relative_to(tmp_path).as_posix()


@pytest.mark.parametrize("typed", [False, True], ids=["legacy", "typed"])
@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
def test_syncer_accepts_compatible_manifest(component_case, tmp_path, typed, enabled):
    category, component_type, _, _ = component_case
    manifest = {"entry_point": "module:Component", "enabled": enabled}
    if typed:
        manifest["type"] = component_type
    manifest_path, member = _write_sync_component(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    assert syncer._load_component_manifest(
        manifest_path=manifest_path,
        member=member,
        expected_component_type=component_type,
    ) == ComponentManifestModel.model_validate(manifest)
    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == ({"test-component": member} if enabled else {})
    assert failures == []


@pytest.mark.parametrize("type_offset", [1, 2, 3])
def test_syncer_rejects_conflicting_type(component_case, tmp_path, type_offset):
    category, expected_type, _, _ = component_case
    component_type = _PUBLIC_TYPES[
        (_PUBLIC_TYPES.index(expected_type) + type_offset) % 4
    ]
    manifest = {
        "entry_point": "module:Component",
        "enabled": True,
        "type": component_type,
    }
    manifest_path, member = _write_sync_component(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    failure = syncer._load_component_manifest(
        manifest_path=manifest_path,
        member=member,
        expected_component_type=expected_type,
    )
    assert isinstance(failure, syncer._ComponentSyncFailure)
    assert failure.member == member
    assert failure.reason == "Invalid manifest.json"
    assert component_type in failure.detail
    assert expected_type in failure.detail
    assert "does not match directory" in failure.detail
    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == {}
    assert failures == [failure]


@pytest.mark.parametrize("fields, detail", _INVALID_MANIFEST_FIELDS)
def test_syncer_rejects_invalid_manifest(component_case, tmp_path, fields, detail):
    category, component_type, _, _ = component_case
    manifest = {
        "entry_point": "module:Component",
        "enabled": True,
        "type": component_type,
    }
    manifest.update(fields)
    manifest_path, member = _write_sync_component(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    failure = syncer._load_component_manifest(
        manifest_path=manifest_path,
        member=member,
        expected_component_type=component_type,
    )
    assert isinstance(failure, syncer._ComponentSyncFailure)
    assert failure.member == member
    assert failure.reason == "Invalid manifest.json"
    assert detail in failure.detail
    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == {}
    assert failures == [failure]


@pytest.mark.parametrize("component_type", _PUBLIC_TYPES)
def test_syncer_accepts_valid_type_without_known_category(tmp_path, component_type):
    manifest = {
        "entry_point": "module:Component",
        "enabled": True,
        "type": component_type,
    }
    manifest_path, member = _write_sync_component(
        tmp_path=tmp_path, category="other", manifest=manifest
    )

    assert syncer._load_component_manifest(
        manifest_path=manifest_path, member=member
    ) == ComponentManifestModel.model_validate(manifest)
    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == {"test-component": member}
    assert failures == []


@pytest.mark.parametrize("fields, detail", _INVALID_MANIFEST_FIELDS)
def test_syncer_rejects_invalid_manifest_without_known_category(
    tmp_path, fields, detail
):
    manifest = {"entry_point": "module:Component", "enabled": True, **fields}
    manifest_path, member = _write_sync_component(
        tmp_path=tmp_path, category="other", manifest=manifest
    )

    failure = syncer._load_component_manifest(
        manifest_path=manifest_path, member=member
    )
    assert isinstance(failure, syncer._ComponentSyncFailure)
    assert failure.reason == "Invalid manifest.json"
    assert detail in failure.detail
    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == {}
    assert failures == [failure]
