import asyncio
import io
import json
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from rich.console import Console

from consortium.server import server_extension_dependency_syncer as syncer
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
from consortium.server.models.extension_models import ExtensionManifestModel
from consortium.server.services.extension_kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.services.extension_kinds.event_hook_kind import EventHookKind
from consortium.server.services.extension_kinds.listener_profile_kind import (
    ListenerProfileKind,
)
from consortium.server.services.extension_kinds.plugin_kind import PluginKind
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
)
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service

_EXTENSION_CASES = [
    pytest.param(
        (
            "plugins",
            "plugin",
            PluginKind,
            InvalidPluginManifestFileSchemaError,
        ),
        id="plugin",
    ),
    pytest.param(
        (
            "event_hooks",
            "event-hook",
            EventHookKind,
            InvalidEventHookManifestFileSchemaError,
        ),
        id="event-hook",
    ),
    pytest.param(
        (
            "listeners",
            "listener",
            ListenerProfileKind,
            InvalidListenerProfileManifestFileSchemaError,
        ),
        id="listener",
    ),
    pytest.param(
        (
            "agents",
            "agent",
            AgentProfileKind,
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


@pytest.fixture(params=_EXTENSION_CASES)
def extension_case(request):
    return request.param


def _make_loader(kind_class, tmp_path):
    release_service = MagicMock()
    release_service.release.version = "0.1.0"
    if kind_class is PluginKind:
        kind = PluginKind(
            app_service=make_app_service(),
            plugin_store_service=MagicMock(),
        )
    elif kind_class is EventHookKind:
        kind = EventHookKind(events_service=MagicMock())
    else:
        kind = kind_class()
    return ExtensionLoaderService(
        kind=kind,
        release_service=release_service,
        paths_service=make_mock_paths_service(consortium_root=tmp_path),
        get_extension_services=MagicMock(),
    )


def _write_sync_extension(tmp_path, category, manifest):
    extension_dir = tmp_path / "extensions" / category / "nested" / "extension"
    extension_dir.mkdir(parents=True)
    manifest_path = extension_dir / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (extension_dir / "pyproject.toml").write_text(
        '[project]\nname = "test-extension"\nversion = "1.0.0"\n',
        encoding="utf-8",
    )
    return extension_dir.relative_to(tmp_path).as_posix()


@pytest.mark.parametrize("fields", _INVALID_MANIFEST_FIELDS)
def test_manifest_model_rejects_invalid_fields(fields):
    manifest = {"entry_point": "module:Extension", "enabled": True, **fields}
    with pytest.raises(ValidationError):
        ExtensionManifestModel.model_validate(manifest)


@pytest.mark.parametrize("extension_type", [None, *_PUBLIC_TYPES])
def test_manifest_model_accepts_legacy_and_typed_manifests(extension_type):
    manifest = {"entry_point": "module:Extension", "enabled": True}
    if extension_type is not None:
        manifest["type"] = extension_type
    model = ExtensionManifestModel.model_validate(manifest)
    assert model.type == extension_type


def test_loader_rejects_conflicting_and_invalid_manifest(extension_case, tmp_path):
    _, expected_type, kind_class, schema_error = extension_case
    loader = _make_loader(kind_class=kind_class, tmp_path=tmp_path)
    conflicting_type = _PUBLIC_TYPES[(_PUBLIC_TYPES.index(expected_type) + 1) % 4]

    for manifest in (
        {"entry_point": "module:Extension", "enabled": True, "type": conflicting_type},
        {"entry_point": "module:Extension", "enabled": "true", "type": expected_type},
    ):
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(schema_error):
            loader.get_extension_from_directory(directory=tmp_path)


@pytest.mark.parametrize(
    ("category", "extension_type", "kind_class", "mock_name"),
    [
        ("plugins", "plugin", PluginKind, "mock_plugin_valid"),
        (
            "event_hooks",
            "event-hook",
            EventHookKind,
            "mock_event_hook_valid",
        ),
    ],
)
def test_typed_extension_loads(
    tmp_path, monkeypatch, category, extension_type, kind_class, mock_name
):
    source = pathlib.Path(__file__).parent / "mocks" / category / mock_name
    extension_dir = tmp_path / f"typed_{mock_name}"
    shutil.copytree(src=source, dst=extension_dir)
    manifest_path = extension_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["type"] = extension_type
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    loader = _make_loader(kind_class=kind_class, tmp_path=tmp_path)

    extension = loader.get_extension_from_directory(directory=extension_dir)

    assert extension is not None
    assert extension.label == f"consortium.tests.services.{mock_name}"


@pytest.mark.parametrize("typed", [False, True], ids=["legacy", "typed"])
@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
def test_syncer_discovers_compatible_manifests(
    extension_case, tmp_path, typed, enabled
):
    category, extension_type, _, _ = extension_case
    manifest = {"entry_point": "module:Extension", "enabled": enabled}
    if typed:
        manifest["type"] = extension_type
    member = _write_sync_extension(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    members, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions", consortium_root_path=tmp_path
    )
    assert members == ({"test-extension": member} if enabled else {})
    assert failures == []


def test_syncer_rejects_conflicting_and_invalid_manifests(extension_case, tmp_path):
    category, expected_type, _, _ = extension_case
    conflicting_type = _PUBLIC_TYPES[(_PUBLIC_TYPES.index(expected_type) + 1) % 4]

    for subdir, manifest in (
        (
            "conflict",
            {
                "entry_point": "module:Extension",
                "enabled": True,
                "type": conflicting_type,
            },
        ),
        (
            "invalid",
            {
                "entry_point": "module:Extension",
                "enabled": "true",
                "type": expected_type,
            },
        ),
    ):
        root = tmp_path / subdir
        member = _write_sync_extension(
            tmp_path=root, category=category, manifest=manifest
        )
        members, failures = syncer._discover_extensions(
            extensions_path=root / "extensions", consortium_root_path=root
        )
        assert members == {}
        assert len(failures) == 1
        assert failures[0].member == member


def test_syncer_handles_unknown_category_valid_and_invalid_manifests(tmp_path):
    valid_root = tmp_path / "valid"
    member = _write_sync_extension(
        tmp_path=valid_root,
        category="other",
        manifest={"entry_point": "module:Extension", "enabled": True, "type": "plugin"},
    )
    members, failures = syncer._discover_extensions(
        extensions_path=valid_root / "extensions", consortium_root_path=valid_root
    )
    assert members == {"test-extension": member}
    assert failures == []

    invalid_root = tmp_path / "invalid"
    _write_sync_extension(
        tmp_path=invalid_root,
        category="other",
        manifest={"entry_point": "module:Extension", "enabled": True, "type": "bad"},
    )
    members, failures = syncer._discover_extensions(
        extensions_path=invalid_root / "extensions", consortium_root_path=invalid_root
    )
    assert members == {}
    assert len(failures) == 1


def test_syncer_aborts_instead_of_syncing_when_extensions_cannot_be_scanned(
    monkeypatch,
):

    output = io.StringIO()
    monkeypatch.setattr(syncer, "_console", Console(file=output, width=200))
    monkeypatch.setattr(
        syncer,
        "_discover_extensions",
        MagicMock(side_effect=PermissionError("Access is denied")),
    )
    lock = MagicMock(side_effect=AssertionError("must not sync a partial scan"))
    monkeypatch.setattr(syncer, "_lock_with_degradation", lock)

    result = asyncio.run(syncer._sync_extension_dependencies())

    assert result is syncer._ExtensionDependencySyncResult.FAILURE
    assert "startup aborted" in output.getvalue()
    assert "Access is denied" in output.getvalue()
    assert "will start without" not in output.getvalue()
    lock.assert_not_called()
