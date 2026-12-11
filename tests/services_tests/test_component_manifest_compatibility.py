import asyncio
import io
import json
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from rich.console import Console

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
from tests.services_tests.conftest import make_app_service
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
    pytest.param({"type": "generator"}, id="unknown-type"),
    pytest.param({"type": "invalid"}, id="invalid-type"),
    pytest.param({"type": None}, id="null-type"),
    pytest.param({"type": 123}, id="integer-type"),
    pytest.param({"type": True}, id="boolean-type"),
    pytest.param({"type": []}, id="array-type"),
    pytest.param({"enabled": 1}, id="integer-enabled"),
    pytest.param({"enabled": "true"}, id="string-enabled"),
    pytest.param({"entry_point": 123}, id="integer-entry-point"),
    pytest.param({"entry_point": "invalid"}, id="bad-entry-point"),
    pytest.param({"unexpected": True}, id="extra-key"),
]


@pytest.fixture(params=_COMPONENT_CASES)
def component_case(request):
    return request.param


def _make_loader(loader_class, tmp_path):
    release_service = MagicMock()
    release_service.release.version = "0.1.0"
    plugin_only = (
        {
            "app_service": make_app_service(),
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


def _write_sync_component(tmp_path, category, manifest):
    component_dir = tmp_path / "components" / category / "nested" / "component"
    component_dir.mkdir(parents=True)
    manifest_path = component_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (component_dir / "pyproject.toml").write_text(
        '[project]\nname = "test-component"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    return component_dir.relative_to(tmp_path).as_posix()


@pytest.mark.parametrize("fields", _INVALID_MANIFEST_FIELDS)
def test_manifest_model_rejects_invalid_fields(fields):
    manifest = {"entry_point": "module:Component", "enabled": True, **fields}
    with pytest.raises(ValidationError):
        ComponentManifestModel.model_validate(manifest)


@pytest.mark.parametrize("component_type", [None, *_PUBLIC_TYPES])
def test_manifest_model_accepts_legacy_and_typed_manifests(component_type):
    manifest = {"entry_point": "module:Component", "enabled": True}
    if component_type is not None:
        manifest["type"] = component_type
    model = ComponentManifestModel.model_validate(manifest)
    assert model.type == component_type


def test_loader_rejects_conflicting_and_invalid_manifest(component_case, tmp_path):
    _, expected_type, loader_class, schema_error = component_case
    loader = _make_loader(loader_class=loader_class, tmp_path=tmp_path)
    conflicting_type = _PUBLIC_TYPES[(_PUBLIC_TYPES.index(expected_type) + 1) % 4]

    for manifest in (
        {"entry_point": "module:Component", "enabled": True, "type": conflicting_type},
        {"entry_point": "module:Component", "enabled": "true", "type": expected_type},
    ):
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(schema_error):
            loader.get_component_from_directory(directory=tmp_path)


@pytest.mark.parametrize(
    ("category", "component_type", "loader_class", "mock_name"),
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


@pytest.mark.parametrize("typed", [False, True], ids=["legacy", "typed"])
@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
def test_syncer_discovers_compatible_manifests(
    component_case, tmp_path, typed, enabled
):
    category, component_type, _, _ = component_case
    manifest = {"entry_point": "module:Component", "enabled": enabled}
    if typed:
        manifest["type"] = component_type
    member = _write_sync_component(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    members, failures = syncer._discover_components(
        components_path=tmp_path / "components", consortium_root_path=tmp_path
    )
    assert members == ({"test-component": member} if enabled else {})
    assert failures == []


def test_syncer_rejects_conflicting_and_invalid_manifests(component_case, tmp_path):
    category, expected_type, _, _ = component_case
    conflicting_type = _PUBLIC_TYPES[(_PUBLIC_TYPES.index(expected_type) + 1) % 4]

    for subdir, manifest in (
        (
            "conflict",
            {
                "entry_point": "module:Component",
                "enabled": True,
                "type": conflicting_type,
            },
        ),
        (
            "invalid",
            {
                "entry_point": "module:Component",
                "enabled": "true",
                "type": expected_type,
            },
        ),
    ):
        root = tmp_path / subdir
        member = _write_sync_component(
            tmp_path=root, category=category, manifest=manifest
        )
        members, failures = syncer._discover_components(
            components_path=root / "components", consortium_root_path=root
        )
        assert members == {}
        assert len(failures) == 1
        assert failures[0].member == member


def test_syncer_handles_unknown_category_valid_and_invalid_manifests(tmp_path):
    valid_root = tmp_path / "valid"
    member = _write_sync_component(
        tmp_path=valid_root,
        category="other",
        manifest={"entry_point": "module:Component", "enabled": True, "type": "plugin"},
    )
    members, failures = syncer._discover_components(
        components_path=valid_root / "components", consortium_root_path=valid_root
    )
    assert members == {"test-component": member}
    assert failures == []

    invalid_root = tmp_path / "invalid"
    _write_sync_component(
        tmp_path=invalid_root,
        category="other",
        manifest={"entry_point": "module:Component", "enabled": True, "type": "bad"},
    )
    members, failures = syncer._discover_components(
        components_path=invalid_root / "components", consortium_root_path=invalid_root
    )
    assert members == {}
    assert len(failures) == 1


def test_syncer_aborts_instead_of_syncing_when_components_cannot_be_scanned(
    monkeypatch,
):

    output = io.StringIO()
    monkeypatch.setattr(syncer, "_console", Console(file=output, width=200))
    monkeypatch.setattr(
        syncer,
        "_discover_components",
        MagicMock(side_effect=PermissionError("Access is denied")),
    )
    lock = MagicMock(side_effect=AssertionError("must not sync a partial scan"))
    monkeypatch.setattr(syncer, "_lock_with_degradation", lock)

    result = asyncio.run(syncer._sync_component_dependencies())

    assert result is syncer._ComponentDependencySyncResult.FAILURE
    assert "startup aborted" in output.getvalue()
    assert "Access is denied" in output.getvalue()
    assert "will start without" not in output.getvalue()
    lock.assert_not_called()
