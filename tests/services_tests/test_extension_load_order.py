from unittest.mock import MagicMock

import packaging.requirements as requirements
import packaging.version as pv
import pytest

from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    ExtensionDependencyCycleError,
    ExtensionDependencyNotFoundError,
    ExtensionDependsOnInvalidExtensionDependencyError,
    IncompatibleExtensionDependencyVersionError,
)
from consortium.server.services.extensions.extension_load_order import (
    resolve_extension_load_order,
)


def test_resolve_order_no_deps():
    comp = MagicMock()
    comp.label = "comp_a"
    comp.extension_dependencies = set()

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp], already_loaded_extensions=[]
    )
    assert len(ordered) == 1
    assert ordered[0].label == "comp_a"
    assert skipped == []


def test_resolve_order_deps_ordered_before_dependents():
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp_b, comp_a], already_loaded_extensions=[]
    )
    assert len(ordered) == 2
    assert ordered[0].label == "comp_a"
    assert ordered[1].label == "comp_b"
    assert skipped == []


def test_resolve_order_missing_dep_skipped():
    comp = MagicMock()
    comp.label = "comp_a"
    comp.extension_dependencies = {requirements.Requirement("ghost_dep")}

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp], already_loaded_extensions=[]
    )
    assert ordered == []
    assert len(skipped) == 1
    _, err = skipped[0]
    assert isinstance(err, ExtensionDependencyNotFoundError)


def test_resolve_order_incompatible_dep_version_skipped():
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = set()
    comp_a.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a>=999.0.0")}

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp_a, comp_b], already_loaded_extensions=[]
    )
    ordered_labels = {c.label for c in ordered}
    skipped_labels = {c.label for c, _ in skipped}
    assert "comp_a" in ordered_labels
    assert "comp_b" in skipped_labels
    _, err = next((c, e) for c, e in skipped if c.label == "comp_b")
    assert isinstance(err, IncompatibleExtensionDependencyVersionError)


def test_resolve_order_dependent_on_skipped_is_also_skipped():
    # comp_a has missing dep -> skipped
    # comp_b depends on comp_a -> also skipped
    comp_a = MagicMock()
    comp_a.label = "comp_a"
    comp_a.extension_dependencies = {requirements.Requirement("no_such_dep")}

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a")}

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp_a, comp_b], already_loaded_extensions=[]
    )
    skipped_labels = {c.label for c, _ in skipped}
    assert "comp_a" in skipped_labels
    assert "comp_b" in skipped_labels


def test_resolve_order_already_loaded_satisfies_dep():
    already = MagicMock()
    already.label = "comp_a"
    already.version = pv.Version("1.0.0")

    comp_b = MagicMock()
    comp_b.label = "comp_b"
    comp_b.extension_dependencies = {requirements.Requirement("comp_a>=1.0.0")}

    ordered, skipped = resolve_extension_load_order(
        extensions=[comp_b], already_loaded_extensions=[already]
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


def test_resolve_order_skips_a_cycle_and_its_dependents_and_loads_the_rest():
    ordered, skipped = resolve_extension_load_order(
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


def test_resolve_order_reports_the_shortest_cycle_through_each_member():
    # "a" is in two cycles; the shorter one is reported for it.
    _, skipped = resolve_extension_load_order(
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


def test_resolve_order_skips_an_extension_that_depends_on_itself():
    ordered, skipped = resolve_extension_load_order(
        extensions=[_extension("selfish", "selfish"), _extension("other")],
        already_loaded_extensions=[],
    )

    assert _labels(ordered) == ["other"]
    error = _skipped_errors(skipped)["selfish"]
    assert isinstance(error, ExtensionDependencyCycleError)
    assert "'selfish -> selfish'" in str(error)


def test_resolve_order_skips_every_extension_with_a_repeated_label_and_dependents():
    first = _extension("twin")
    second = _extension("twin")
    ordered, skipped = resolve_extension_load_order(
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


def test_resolve_order_skips_a_label_already_loaded_and_keeps_its_dependents():
    loaded = _extension("taken", version="2.0.0")
    newcomer = _extension("taken", version="1.0.0")
    ordered, skipped = resolve_extension_load_order(
        extensions=[newcomer, _extension("on_taken", "taken>=2")],
        already_loaded_extensions=[loaded],
    )

    # The dependent is checked against the loaded extension, not the skipped one.
    assert _labels(ordered) == ["on_taken"]
    assert skipped == [(newcomer, skipped[0][1])]
    assert isinstance(skipped[0][1], ConflictingExtensionLabelError)


def test_resolve_order_skips_one_extension_passed_twice():
    extension = _extension("twice")

    ordered, skipped = resolve_extension_load_order(
        extensions=[extension, extension], already_loaded_extensions=[]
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
def test_resolve_order_checks_a_dependency_the_same_whatever_its_label(failing_label):
    # The dependency fails its own check. Whether its label sorts before or after the
    # dependent's, the dependent's version requirement is still checked against it.
    ordered, skipped = resolve_extension_load_order(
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


def test_resolve_order_skips_dependents_down_a_chain():
    ordered, skipped = resolve_extension_load_order(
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


def test_resolve_order_does_not_depend_on_the_input_order():
    extensions = [
        _extension("d", "b", "c"),
        _extension("c", "a"),
        _extension("b", "a"),
        _extension("a"),
        _extension("e"),
    ]

    for permutation in (extensions, extensions[::-1], extensions[2:] + extensions[:2]):
        ordered, skipped = resolve_extension_load_order(
            extensions=permutation, already_loaded_extensions=[]
        )
        assert _labels(ordered) == ["a", "e", "b", "c", "d"]
        assert skipped == []
