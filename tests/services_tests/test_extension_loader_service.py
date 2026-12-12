import json
import pathlib
from unittest.mock import MagicMock

import packaging.requirements as requirements
import packaging.version as pv
import pytest

from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionLabelError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    ExtensionDependencyCycleError,
    ExtensionDependencyNotFoundError,
    ExtensionDependsOnInvalidExtensionDependencyError,
    ExtensionEntryPointModuleNotFoundError,
    ExtensionInterfaceError,
    ExtensionManifestFileNotFoundError,
    ExtensionSymbolNotFoundError,
    IncompatibleExtensionDependencyVersionError,
    IncompatibleExtensionFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalExtensionError,
    InvalidExtensionManifestFileJSONError,
    InvalidExtensionManifestFileSchemaError,
    InvalidExtensionPyProjectFileDependencyError,
    InvalidExtensionPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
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
    resolve_extension_load_order,
)
from tests.services_tests.conftest import make_app_service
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
    return ExtensionLoaderService(
        kind=PluginKind(
            app_service=make_app_service(),
            plugin_store_service=MagicMock(),
        ),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_extension_services=MagicMock(),
    )


@pytest.fixture(scope="module")
def event_hook_loader(mock_release_service):
    return ExtensionLoaderService(
        kind=EventHookKind(events_service=MagicMock()),
        release_service=mock_release_service,
        paths_service=make_mock_paths_service(consortium_root=_CONSORTIUM_ROOT),
        get_extension_services=MagicMock(),
    )


# --- Valid loading ---


def test_valid_plugin_loads(plugin_loader):
    plugin = plugin_loader.get_extension_from_directory(
        _MOCK_PLUGINS / "mock_plugin_valid"
    )
    assert plugin is not None
    assert plugin.label == "consortium.tests.services.mock_plugin_valid"


def test_disabled_plugin_returns_none(plugin_loader):
    result = plugin_loader.get_extension_from_directory(
        _MOCK_PLUGINS / "mock_plugin_disabled"
    )
    assert result is None


def test_disabled_plugin_with_ignore_flag_loads(plugin_loader):
    result = plugin_loader.get_extension_from_directory(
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
        ("mock_plugin_missing_dep", ThirdPartyDependencyNotFoundError),
        ("mock_plugin_incompatible_dep", IncompatibleThirdPartyDependencyVersionError),
        ("mock_plugin_bad_dep_format", InvalidExtensionPyProjectFileDependencyError),
        ("mock_plugin_no_module", ExtensionEntryPointModuleNotFoundError),
        ("mock_plugin_bad_symbol", ExtensionSymbolNotFoundError),
        ("mock_plugin_bad_interface", ExtensionInterfaceError),
        ("mock_plugin_bad_version", IncompatibleExtensionFrameworkVersionError),
        ("mock_plugin_import_error", InternalExtensionError),
        ("mock_plugin_init_error", InternalExtensionError),
    ],
)
def test_a_broken_plugin_is_refused_with_its_error(plugin_loader, mock_plugin, error):
    with pytest.raises(error):
        plugin_loader.get_extension_from_directory(_MOCK_PLUGINS / mock_plugin)


def test_missing_manifest_raises(plugin_loader, tmp_path):
    with pytest.raises(ExtensionManifestFileNotFoundError):
        plugin_loader.get_extension_from_directory(tmp_path)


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
        plugin_loader.get_extension_from_directory(directory=tmp_path)


# --- Event hook loader ---


def test_valid_event_hook_loads(event_hook_loader):
    event_hook = event_hook_loader.get_extension_from_directory(
        _MOCK_EVENT_HOOKS / "mock_event_hook_valid"
    )
    assert event_hook is not None
    assert event_hook.label == "consortium.tests.services.mock_event_hook_valid"


def test_disabled_event_hook_returns_none(event_hook_loader):
    result = event_hook_loader.get_extension_from_directory(
        _MOCK_EVENT_HOOKS / "mock_event_hook_disabled"
    )
    assert result is None


# --- Metadata errors pass through for every kind ---


@pytest.mark.parametrize(
    "kind",
    [PluginKind, EventHookKind, AgentProfileKind, ListenerProfileKind],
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
        loader.get_extension_from_directory(directory)


# --- resolve_extension_load_order ---


# The module function the extensions service orders a batch with.
def _resolve_order(loader, extensions, already_loaded_extensions):
    return resolve_extension_load_order(
        extensions=extensions,
        already_loaded_extensions=already_loaded_extensions,
    )


def test_resolve_order_no_deps(plugin_loader):
    comp = MagicMock()
    comp.label = "comp_a"
    comp.extension_dependencies = set()

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp], already_loaded_extensions=[]
    )
    assert len(ordered) == 1
    assert ordered[0].label == "comp_a"
    assert skipped == []


def test_resolve_order_deps_ordered_before_dependents(plugin_loader):
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp_b, comp_a], already_loaded_extensions=[]
    )
    assert len(ordered) == 2
    assert ordered[0].label == "comp_a"
    assert ordered[1].label == "comp_b"
    assert skipped == []


def test_resolve_order_missing_dep_skipped(plugin_loader):
    comp = MagicMock()
    comp.label = "comp_a"
    comp.extension_dependencies = {requirements.Requirement("ghost_dep")}

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp], already_loaded_extensions=[]
    )
    assert ordered == []
    assert len(skipped) == 1
    _, err = skipped[0]
    assert isinstance(err, ExtensionDependencyNotFoundError)


def test_resolve_order_incompatible_dep_version_skipped(plugin_loader):
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a>=999.0.0")}

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp_a, comp_b], already_loaded_extensions=[]
    )
    ordered_labels = {c.label for c in ordered}
    skipped_labels = {c.label for c, _ in skipped}
    assert "comp_a" in ordered_labels
    assert "comp_b" in skipped_labels
    _, err = next((c, e) for c, e in skipped if c.label == "comp_b")
    assert isinstance(err, IncompatibleExtensionDependencyVersionError)


def test_resolve_order_dependent_on_skipped_is_also_skipped(plugin_loader):
    # comp_a has missing dep -> skipped
    # comp_b depends on comp_a -> also skipped
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = {requirements.Requirement("no_such_dep")}

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp_a, comp_b], already_loaded_extensions=[]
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
    comp_b.extension_dependencies = {requirements.Requirement("comp_a>=1.0.0")}

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[comp_b], already_loaded_extensions=[already]
    )
    assert len(ordered) == 1
    assert ordered[0].label == "comp_b"
    assert skipped == []


def _extension(label, *dependencies, version="1.0.0"):
    extension = MagicMock()
    extension.label = label
    extension.version = pv.Version(version)
    extension.extension_dependencies = {
        requirements.Requirement(dependency) for dependency in dependencies
    }
    extension.__str__.return_value = label
    return extension


def _labels(extensions):
    return [extension.label for extension in extensions]


def _skipped_errors(skipped):
    return {extension.label: error for extension, error in skipped}


def test_resolve_order_skips_a_cycle_and_its_dependents_and_loads_the_rest(
    plugin_loader,
):
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[
            _extension("cycle_a", "cycle_b"),
            _extension("cycle_b", "cycle_c"),
            _extension("cycle_c", "cycle_a"),
            _extension("on_cycle", "cycle_b"),
            _extension("on_dependent", "on_cycle"),
            _extension("base"),
            _extension("on_base", "base"),
        ],
        already_loaded_extensions=[],
    )

    assert _labels(ordered) == ["base", "on_base"]
    errors = _skipped_errors(skipped)
    assert errors.keys() == {
        "cycle_a",
        "cycle_b",
        "cycle_c",
        "on_cycle",
        "on_dependent",
    }
    for label, cycle in [
        ("cycle_a", "cycle_a -> cycle_b -> cycle_c -> cycle_a"),
        ("cycle_b", "cycle_b -> cycle_c -> cycle_a -> cycle_b"),
        ("cycle_c", "cycle_c -> cycle_a -> cycle_b -> cycle_c"),
    ]:
        assert isinstance(errors[label], ExtensionDependencyCycleError)
        assert f"'{cycle}'" in str(errors[label])
    assert isinstance(
        errors["on_cycle"], ExtensionDependsOnInvalidExtensionDependencyError
    )
    assert "'cycle_b'" in str(errors["on_cycle"])
    assert isinstance(
        errors["on_dependent"], ExtensionDependsOnInvalidExtensionDependencyError
    )
    assert "'on_cycle'" in str(errors["on_dependent"])


def test_resolve_order_reports_the_shortest_cycle_through_each_member(plugin_loader):
    # "a" is in two cycles; the shorter one is reported for it.
    _, skipped = _resolve_order(
        plugin_loader,
        extensions=[
            _extension("a", "b", "c"),
            _extension("b", "a"),
            _extension("c", "d"),
            _extension("d", "a"),
        ],
        already_loaded_extensions=[],
    )

    errors = _skipped_errors(skipped)
    assert "'a -> b -> a'" in str(errors["a"])
    assert "'c -> d -> a -> c'" in str(errors["c"])


def test_resolve_order_skips_an_extension_that_depends_on_itself(plugin_loader):
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[_extension("selfish", "selfish"), _extension("other")],
        already_loaded_extensions=[],
    )

    assert _labels(ordered) == ["other"]
    error = _skipped_errors(skipped)["selfish"]
    assert isinstance(error, ExtensionDependencyCycleError)
    assert "'selfish -> selfish'" in str(error)


def test_resolve_order_skips_every_extension_with_a_repeated_label_and_dependents(
    plugin_loader,
):
    first = _extension("twin")
    second = _extension("twin")
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[first, second, _extension("on_twin", "twin"), _extension("solo")],
        already_loaded_extensions=[],
    )

    assert _labels(ordered) == ["solo"]
    skipped_extensions = [extension for extension, _ in skipped]
    assert first in skipped_extensions
    assert second in skipped_extensions
    for extension, error in skipped:
        if extension.label == "twin":
            assert isinstance(error, ConflictingExtensionLabelError)
    # A dependency on a repeated label is invalid, not missing.
    on_twin_error = _skipped_errors(skipped)["on_twin"]
    assert isinstance(on_twin_error, ExtensionDependsOnInvalidExtensionDependencyError)


def test_resolve_order_skips_a_label_already_loaded_and_keeps_its_dependents(
    plugin_loader,
):
    loaded = _extension("taken", version="2.0.0")
    newcomer = _extension("taken", version="1.0.0")
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[newcomer, _extension("on_taken", "taken>=2")],
        already_loaded_extensions=[loaded],
    )

    # The dependent is checked against the loaded extension, not the skipped one.
    assert _labels(ordered) == ["on_taken"]
    assert skipped == [(newcomer, skipped[0][1])]
    assert isinstance(skipped[0][1], ConflictingExtensionLabelError)


def test_resolve_order_skips_one_extension_passed_twice(plugin_loader):
    extension = _extension("twice")

    ordered, skipped = _resolve_order(
        plugin_loader, extensions=[extension, extension], already_loaded_extensions=[]
    )

    assert ordered == []
    assert [skipped_extension for skipped_extension, _ in skipped] == [
        extension,
        extension,
    ]
    assert all(
        isinstance(error, ConflictingExtensionLabelError) for _, error in skipped
    )


@pytest.mark.parametrize("failing_label", ["a_failing", "z_failing"])
def test_resolve_order_checks_a_dependency_the_same_whatever_its_label(
    plugin_loader, failing_label
):
    # The dependency fails its own check. Whether its label sorts before or after the
    # dependent's, the dependent's version requirement is still checked against it.
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[
            _extension(failing_label, "missing"),
            _extension("m_dependent", f"{failing_label}>=2"),
        ],
        already_loaded_extensions=[],
    )

    assert ordered == []
    errors = _skipped_errors(skipped)
    assert isinstance(errors[failing_label], ExtensionDependencyNotFoundError)
    assert isinstance(
        errors["m_dependent"], IncompatibleExtensionDependencyVersionError
    )


def test_resolve_order_skips_dependents_down_a_chain(plugin_loader):
    ordered, skipped = _resolve_order(
        plugin_loader,
        extensions=[
            _extension("third", "second"),
            _extension("second", "first"),
            _extension("first", "missing"),
        ],
        already_loaded_extensions=[],
    )

    assert ordered == []
    errors = _skipped_errors(skipped)
    assert isinstance(errors["first"], ExtensionDependencyNotFoundError)
    assert "'first'" in str(errors["second"])
    assert "'second'" in str(errors["third"])


def test_resolve_order_does_not_depend_on_the_input_order(plugin_loader):
    extensions = [
        _extension("d", "b", "c"),
        _extension("c", "a"),
        _extension("b", "a"),
        _extension("a"),
        _extension("e"),
    ]

    for permutation in (extensions, extensions[::-1], extensions[2:] + extensions[:2]):
        ordered, skipped = _resolve_order(
            plugin_loader, extensions=permutation, already_loaded_extensions=[]
        )
        assert _labels(ordered) == ["a", "e", "b", "c", "d"]
        assert skipped == []
