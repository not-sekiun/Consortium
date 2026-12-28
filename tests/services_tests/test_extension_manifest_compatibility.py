import asyncio
import io
import json
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError
from rich.console import Console

from consortium.framework.service_exceptions.extensions_service_exceptions import (
    InvalidExtensionManifestFileSchemaError,
)
from consortium.server import server_extension_dependency_syncer as syncer
from consortium.server.models.extension_models import ExtensionManifestModel
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.extensions.extension_loader_service import (
    ExtensionLoaderService,
)
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.listener_template_kind import (
    ListenerTemplateKind,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from tests.services_tests.mocks.paths_service import make_mock_paths_service

_EXTENSION_CASES = [
    pytest.param(
        (
            "plugins",
            "plugin",
            PluginKind,
            InvalidExtensionManifestFileSchemaError,
        ),
        id="plugin",
    ),
    pytest.param(
        (
            "event_hooks",
            "event-hook",
            EventHookKind,
            InvalidExtensionManifestFileSchemaError,
        ),
        id="event-hook",
    ),
    pytest.param(
        (
            "listeners",
            "listener",
            ListenerTemplateKind,
            InvalidExtensionManifestFileSchemaError,
        ),
        id="listener",
    ),
    pytest.param(
        (
            "agents",
            "agent",
            AgentTemplateKind,
            InvalidExtensionManifestFileSchemaError,
        ),
        id="agent",
    ),
    pytest.param(
        (
            "handlers",
            "agent-handler",
            AgentHandlerKind,
            InvalidExtensionManifestFileSchemaError,
        ),
        id="agent-handler",
    ),
]
_PUBLIC_TYPES = ["plugin", "event-hook", "listener", "agent", "agent-handler"]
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
        kind = PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel())
    elif kind_class is EventHookKind:
        kind = EventHookKind(
            events_service=MagicMock(),
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        )
    elif kind_class is AgentTemplateKind:
        kind = AgentTemplateKind(
            extension_registry=MagicMock(), agent_handler_kind=MagicMock()
        )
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


@pytest.mark.parametrize("extension_type", _PUBLIC_TYPES)
def test_manifest_model_accepts_typed_manifests(extension_type):
    manifest = {
        "entry_point": "module:Extension",
        "enabled": True,
        "type": extension_type,
    }
    model = ExtensionManifestModel.model_validate(manifest)
    assert model.type == extension_type


def test_manifest_model_rejects_missing_type():
    with pytest.raises(ValidationError):
        ExtensionManifestModel.model_validate(
            {"entry_point": "module:Extension", "enabled": True}
        )


def test_loader_rejects_conflicting_and_invalid_manifest(extension_case, tmp_path):
    _, expected_type, kind_class, schema_error = extension_case
    loader = _make_loader(kind_class=kind_class, tmp_path=tmp_path)
    conflicting_type = _PUBLIC_TYPES[(_PUBLIC_TYPES.index(expected_type) + 1) % 4]

    for manifest in (
        {"entry_point": "module:Extension", "enabled": True},
        {"entry_point": "module:Extension", "enabled": True, "type": conflicting_type},
        {"entry_point": "module:Extension", "enabled": "true", "type": expected_type},
    ):
        (tmp_path / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with pytest.raises(schema_error):
            loader.discover_extension(directory=tmp_path)


@pytest.mark.parametrize(
    ("category", "kind_class", "mock_name"),
    [
        ("plugins", PluginKind, "mock_plugin_valid"),
        ("event_hooks", EventHookKind, "mock_event_hook_valid"),
    ],
)
def test_valid_extension_loads(tmp_path, monkeypatch, category, kind_class, mock_name):
    source = pathlib.Path(__file__).parent / "mocks" / category / mock_name
    extension_dir = tmp_path / f"loaded_{mock_name}"
    shutil.copytree(src=source, dst=extension_dir)
    monkeypatch.syspath_prepend(str(tmp_path))
    loader = _make_loader(kind_class=kind_class, tmp_path=tmp_path)

    extension = loader.discover_extension(directory=extension_dir)

    assert extension is not None
    assert extension.label == f"consortium.tests.services.{mock_name}"


@pytest.mark.parametrize("enabled", [False, True], ids=["disabled", "enabled"])
def test_syncer_discovers_manifests(extension_case, tmp_path, enabled):
    category, extension_type, _, _ = extension_case
    manifest = {
        "entry_point": "module:Extension",
        "enabled": enabled,
        "type": extension_type,
    }
    member = _write_sync_extension(
        tmp_path=tmp_path, category=category, manifest=manifest
    )

    members, _, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[],
    )
    assert members == ({"test-extension": member} if enabled else {})
    assert failures == []


def test_syncer_keeps_extensions_of_a_disabled_type_but_does_not_install_them(
    extension_case, tmp_path
):
    category, extension_type, _, _ = extension_case
    member = _write_sync_extension(
        tmp_path=tmp_path,
        category=category,
        manifest={
            "entry_point": "module:Extension",
            "enabled": True,
            "type": extension_type,
        },
    )

    members, not_installed, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[extension_type],
    )
    # Still in the workspace, so `pyproject.toml` and `uv.lock` do not change.
    assert members == {"test-extension": member}
    assert not_installed == {"test-extension"}
    assert failures == []


@pytest.mark.parametrize("name", ["manifest.json", "pyproject.toml"])
def test_syncer_reports_a_file_that_is_not_utf8(tmp_path, name):
    member = _write_sync_extension(
        tmp_path=tmp_path,
        category="plugins",
        manifest={"entry_point": "module:Extension", "enabled": True, "type": "plugin"},
    )
    (tmp_path / member / name).write_bytes(b"\xff")

    members, _, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[],
    )
    assert members == {}
    assert [failure.member for failure in failures] == [member]


def test_syncer_rejects_invalid_and_typeless_manifests(extension_case, tmp_path):
    category, expected_type, _, _ = extension_case

    for subdir, manifest in (
        (
            "invalid",
            {
                "entry_point": "module:Extension",
                "enabled": "true",
                "type": expected_type,
            },
        ),
        # The server will not load an extension without a type, so its dependencies
        # are not installed either, whether it is enabled or not.
        ("typeless", {"entry_point": "module:Extension", "enabled": True}),
        ("typeless_disabled", {"entry_point": "module:Extension", "enabled": False}),
    ):
        root = tmp_path / subdir
        member = _write_sync_extension(
            tmp_path=root, category=category, manifest=manifest
        )
        members, _, failures = syncer._discover_extensions(
            extensions_path=root / "extensions",
            consortium_root_path=root,
            disabled_types=[],
        )
        assert members == {}
        assert len(failures) == 1
        assert failures[0].member == member
    assert "type: Field required" in failures[0].detail


@pytest.mark.parametrize("category", ["other", "a/b", "agents", "plugins", ""])
def test_syncer_finds_extensions_in_any_folder_by_manifest_type(tmp_path, category):
    # The folder is a convention: a `type` that differs from the category folder is
    # fine, and an extension outside every category folder is found too.
    member = _write_sync_extension(
        tmp_path=tmp_path,
        category=category,
        manifest={"entry_point": "module:Extension", "enabled": True, "type": "plugin"},
    )
    members, _, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[],
    )
    assert members == {"test-extension": member}
    assert failures == []


def test_syncer_rejects_an_unknown_type(tmp_path):
    _write_sync_extension(
        tmp_path=tmp_path,
        category="other",
        manifest={"entry_point": "module:Extension", "enabled": True, "type": "bad"},
    )
    members, _, failures = syncer._discover_extensions(
        extensions_path=tmp_path / "extensions",
        consortium_root_path=tmp_path,
        disabled_types=[],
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

    result = asyncio.run(syncer._sync_extension_dependencies(disabled_types=[]))

    assert result is syncer._ExtensionDependencySyncResult.FAILURE
    assert "startup aborted" in output.getvalue()
    assert "Access is denied" in output.getvalue()
    assert "will start without" not in output.getvalue()
    lock.assert_not_called()
