import json
import pathlib
import shutil
from unittest.mock import MagicMock

import pytest

from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionLabelError,
)
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionEntryPointModuleNotFoundError,
    ExtensionInterfaceError,
    ExtensionManifestFileNotFoundError,
    ExtensionSymbolNotFoundError,
    IncompatibleExtensionFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalExtensionError,
    InvalidExtensionManifestFileJSONError,
    InvalidExtensionManifestFileSchemaError,
    InvalidExtensionPyProjectFileDependencyError,
    InvalidExtensionPyProjectFileError,
    InvalidExtensionPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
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

_HERE = pathlib.Path(__file__).parent
_MOCK_PLUGINS = _HERE / "mocks" / "plugins"
_MOCK_EVENT_HOOKS = _HERE / "mocks" / "event_hooks"
_API_MOCKS = _HERE.parent / "api_tests" / "mocks"
_CONSORTIUM_ROOT = _HERE.parent.parent


@pytest.fixture(scope="module")
def mock_release_service():
    svc = MagicMock()
    svc.current.version = "0.1.0"
    return svc


@pytest.fixture(scope="module")
def plugin_loader(mock_release_service):
    return ExtensionLoaderService(
        kind=PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel()),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_extension_services=MagicMock(),
    )


@pytest.fixture(scope="module")
def event_hook_loader(mock_release_service):
    return ExtensionLoaderService(
        kind=EventHookKind(
            events_service=MagicMock(),
            extension_timeouts=ExtensionTimeoutsConfigModel(),
        ),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_extension_services=MagicMock(),
    )


# --- Valid loading ---


def test_valid_plugin_loads(plugin_loader):
    plugin = plugin_loader.discover_extension(_MOCK_PLUGINS / "mock_plugin_valid")
    assert plugin is not None
    assert plugin.label == "consortium.tests.services.mock_plugin_valid"


def test_disabled_plugin_returns_none(plugin_loader):
    result = plugin_loader.discover_extension(_MOCK_PLUGINS / "mock_plugin_disabled")
    assert result is None


def test_disabled_plugin_with_ignore_flag_loads(plugin_loader):
    result = plugin_loader.discover_extension(
        _MOCK_PLUGINS / "mock_plugin_disabled",
        ignore_enabled_extension_flag=True,
    )
    assert result is not None


# --- Manifest errors ---


@pytest.mark.parametrize(
    ("mock_plugin", "error"),
    [
        ("mock_plugin_bad_json", InvalidExtensionManifestFileJSONError),
        ("mock_plugin_bad_schema", InvalidExtensionManifestFileSchemaError),
        ("mock_plugin_bad_entry_point", InvalidExtensionManifestFileSchemaError),
        ("mock_plugin_bad_toml", InvalidExtensionPyProjectFileTOMLError),
        ("mock_plugin_bad_toml", InvalidExtensionPyProjectFileError),
        ("mock_plugin_missing_dep", ThirdPartyDependencyNotFoundError),
        ("mock_plugin_incompatible_dep", IncompatibleThirdPartyDependencyVersionError),
        ("mock_plugin_bad_dep_format", InvalidExtensionPyProjectFileDependencyError),
        ("mock_plugin_bad_dep_format", InvalidExtensionPyProjectFileError),
        ("mock_plugin_no_module", ExtensionEntryPointModuleNotFoundError),
        ("mock_plugin_bad_symbol", ExtensionSymbolNotFoundError),
        ("mock_plugin_bad_interface", ExtensionInterfaceError),
        ("mock_plugin_bad_version", IncompatibleExtensionFrameworkVersionError),
        ("mock_plugin_import_error", InternalExtensionError),
    ],
)
def test_a_broken_plugin_is_refused_with_its_error(plugin_loader, mock_plugin, error):
    with pytest.raises(error):
        plugin_loader.discover_extension(_MOCK_PLUGINS / mock_plugin)


def test_a_dependency_that_does_not_apply_to_this_platform_is_not_required(
    plugin_loader, tmp_path
):
    pyproject = tmp_path / "pyproject.toml"
    pyproject.write_text(
        "[project]\n"
        "dependencies = [\"no-such-package-xyz; sys_platform == 'atari'\", "
        "\"packaging; python_version >= '3'\"]\n",
        encoding="utf-8",
    )

    dependencies = plugin_loader._validate_pyproject_toml_file_third_party_dependencies(
        extension_directory=tmp_path, pyproject_filepath=pyproject
    )

    assert [dependency.name for dependency in dependencies] == ["packaging"]


def test_an_extensions_init_runs_when_it_is_created_not_when_it_is_discovered(
    plugin_loader,
):
    discovered = plugin_loader.discover_extension(
        _MOCK_PLUGINS / "mock_plugin_init_error"
    )

    with pytest.raises(InternalExtensionError):
        plugin_loader.create_extension(discovered)


def test_missing_manifest_raises(plugin_loader, tmp_path):
    with pytest.raises(ExtensionManifestFileNotFoundError):
        plugin_loader.discover_extension(tmp_path)


@pytest.mark.parametrize(
    "entry_point",
    [
        "/abs/path/mod:Sym",  # absolute path escapes the extension dir
        "a..b:Sym",  # empty dotted part is not an identifier
        "a-b:Sym",  # hyphen is not an identifier
        "a/b:Sym",  # path separator is not an identifier
        "mod:Sym-bol",  # symbol is not an identifier
    ],
)
def test_non_identifier_entry_point_rejected(plugin_loader, tmp_path, entry_point):
    # The module path becomes a filesystem path under the extension dir, so a part that
    # is not a plain identifier is rejected before it can escape that directory.
    (tmp_path / "manifest.json").write_text(
        json.dumps({"entry_point": entry_point, "enabled": True}),
        encoding="utf-8",
    )
    with pytest.raises(InvalidExtensionManifestFileSchemaError):
        plugin_loader.discover_extension(directory=tmp_path)


# --- Event hook loader ---


def test_valid_event_hook_loads(event_hook_loader):
    event_hook = event_hook_loader.discover_extension(
        _MOCK_EVENT_HOOKS / "mock_event_hook_valid"
    )
    assert event_hook is not None
    assert event_hook.label == "consortium.tests.services.mock_event_hook_valid"


def test_disabled_event_hook_returns_none(event_hook_loader):
    result = event_hook_loader.discover_extension(
        _MOCK_EVENT_HOOKS / "mock_event_hook_disabled"
    )
    assert result is None


# --- Metadata errors pass through for every kind ---


@pytest.mark.parametrize(
    "kind",
    [
        PluginKind,
        EventHookKind,
        AgentHandlerKind,
        AgentTemplateKind,
        ListenerTemplateKind,
    ],
)
def test_a_metadata_error_passes_through_the_loader_for_every_kind(kind):
    # A bad label raised while an extension's class is defined is the extension author's
    # mistake and must reach them as is, not wrapped as an internal error.
    assert issubclass(InvalidExtensionLabelError, kind.framework_error)


@pytest.mark.parametrize(
    ("loader_fixture", "directory"),
    [
        ("plugin_loader", _MOCK_PLUGINS / "mock_plugin_bad_label"),
        ("event_hook_loader", _MOCK_EVENT_HOOKS / "mock_event_hook_bad_label"),
    ],
    ids=["plugin", "event hook"],
)
def test_an_extension_with_an_invalid_label_is_reported_as_such_not_as_internal(
    request, loader_fixture, directory
):
    loader = request.getfixturevalue(loader_fixture)
    with pytest.raises(InvalidExtensionLabelError):
        loader.discover_extension(directory)


# --- Services are bound before construction ---

_RECORD_SERVICES_AT_INIT = """

    def __init__(self):
        super().__init__()
        self.services_at_init = self.services
"""


def test_an_extension_can_use_its_services_in_init(
    mock_release_service, extension_directory
):
    directory = extension_directory / "mock_handler_1"
    shutil.copytree(_API_MOCKS / "mock_handler_1", directory)
    with (directory / "agent_handler.py").open("a", encoding="utf-8") as source:
        source.write(_RECORD_SERVICES_AT_INIT)
    extension_services = object()
    loader = ExtensionLoaderService(
        kind=AgentHandlerKind(),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(
            consortium_root=extension_directory.parent
        ),
        get_extension_services=lambda extension_label: extension_services,
    )

    handler = loader.create_extension(loader.discover_extension(directory))

    assert handler.services_at_init is extension_services


def test_a_failure_to_build_an_extensions_services_is_a_loader_error(
    mock_release_service,
):
    def failing_services(extension_label):
        raise RuntimeError("no services")

    loader = ExtensionLoaderService(
        kind=PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel()),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_extension_services=failing_services,
    )

    discovered = loader.discover_extension(_MOCK_PLUGINS / "mock_plugin_valid")
    with pytest.raises(InternalExtensionError):
        loader.create_extension(discovered)
