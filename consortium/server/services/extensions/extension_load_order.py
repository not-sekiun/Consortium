import collections
import contextlib
import graphlib
from collections.abc import Callable, Collection
from typing import Any, Protocol

import packaging.requirements as requirements

from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    ExtensionDependencyCycleError,
    ExtensionDependencyError,
    ExtensionDependencyNotFoundError,
    ExtensionDependsOnInvalidExtensionDependencyError,
    IncompatibleExtensionDependencyVersionError,
)


# What load ordering reads from an extension. `extension_dependencies` is typed loosely
# because `ExtensionMetadata` declares `set[str]` but coerces each entry to a
# `Requirement` when the class is defined.
class _OrderableExtension(Protocol):
    @property
    def label(self) -> str: ...

    @property
    def extension_dependencies(self) -> Collection[Any]: ...


def validate_extension_dependencies(
    extension: Any,
    available_extensions: list[Any],
) -> None:
    """Checks that every extension an extension depends on is available, at a compatible version.

    Args:
        extension: The extension whose `extension_dependencies` are checked.
        available_extensions: The extensions it may depend on.

    Raises:
        ExtensionDependencyNotFoundError: If no available extension has a dependency's
            label.
        IncompatibleExtensionDependencyVersionError: If the available extension's
            version does not satisfy a dependency's specifier.
    """
    label_extension_map = {
        available_extension.label: available_extension
        for available_extension in available_extensions
    }
    for dependency in extension.extension_dependencies:
        _validate_extension_dependency(
            extension=extension,
            dependency=dependency,
            label_extension_map=label_extension_map,
        )


def resolve_extension_load_order[LoadedT: _OrderableExtension](
    extensions: list[LoadedT],
    already_loaded_extensions: list[Any],
    get_priority: Callable[[Any], int] | None = None,
) -> tuple[
    list[LoadedT],
    list[tuple[LoadedT, ExtensionDependencyError]],
]:
    """Works out the order to load a batch of extensions in, skipping the ones that can't load.

    An extension is skipped, with the reason, when:

    - its label is also used by another extension in the batch (all of them are
      skipped) or by an already loaded extension
    - one of its `extension_dependencies` is missing or has an incompatible version
    - it is part of a dependency cycle
    - it depends, directly or through others, on an extension skipped for any of
      these reasons

    A dependency on an already loaded extension is checked against that extension
    and adds no ordering. The rest are loaded in dependency order: each extension
    comes after every extension of the batch it depends on. The load order, and
    which extensions are skipped and why, do not depend on the order of
    `extensions`: extensions that are ready to load at the same point come in label
    order, or in priority order first if `get_priority` is given.

    Args:
        extensions: The extensions to load.
        already_loaded_extensions: The extensions that are already loaded.
        get_priority: Returns a number for an extension, the lower the earlier. When
            extensions of several kinds are ready at the same point, the ones with the
            lowest priority come first, and label order breaks the ties. Without it,
            label order alone does.

    Returns:
        The extensions to load, in load order, and each skipped extension with the
        reason it was skipped.
    """
    already_loaded_label_extension_map = {
        extension.label: extension for extension in already_loaded_extensions
    }
    skipped_extensions: list[tuple[LoadedT, ExtensionDependencyError]] = []
    # Labels whose extensions were skipped. A batch extension that depends on one of
    # them is skipped too, unless an already loaded extension has that label.
    invalid_labels: set[str] = set()

    # A label used twice makes a dependency on it ambiguous, so every batch
    # extension with a repeated label is skipped.
    batch_label_extensions_map: dict[str, list[LoadedT]] = {}
    for extension in extensions:
        batch_label_extensions_map.setdefault(extension.label, []).append(extension)
    candidate_label_extension_map: dict[str, LoadedT] = {}
    for label in sorted(batch_label_extensions_map):
        same_label_extensions = batch_label_extensions_map[label]
        if label in already_loaded_label_extension_map:
            for extension in same_label_extensions:
                skipped_extensions.append(
                    (
                        extension,
                        ConflictingExtensionLabelError(
                            extension_str=str(extension),
                            label=label,
                            conflicting_extension_str=str(
                                already_loaded_label_extension_map[label]
                            ),
                        ),
                    )
                )
        elif len(same_label_extensions) > 1:
            for index, extension in enumerate(same_label_extensions):
                conflicting_extension = same_label_extensions[0 if index else 1]
                skipped_extensions.append(
                    (
                        extension,
                        ConflictingExtensionLabelError(
                            extension_str=str(extension),
                            label=label,
                            conflicting_extension_str=str(conflicting_extension),
                        ),
                    )
                )
            invalid_labels.add(label)
        else:
            candidate_label_extension_map[label] = same_label_extensions[0]
    repeated_labels = frozenset(invalid_labels)

    # Check every dependency that is not on a repeated label against the extensions
    # that are loaded or may load. A dependency on a repeated label is handled when
    # dependents are pruned below. Failures join `invalid_labels` only after the
    # loop, so each extension is checked the same way whatever the label order.
    available_label_extension_map: dict[str, Any] = {
        **candidate_label_extension_map,
        **already_loaded_label_extension_map,
    }
    failed_labels: set[str] = set()
    for label in sorted(candidate_label_extension_map):
        extension = candidate_label_extension_map[label]
        try:
            for dependency in sorted(
                extension.extension_dependencies,
                key=lambda dependency: (dependency.name, str(dependency)),
            ):
                if dependency.name in repeated_labels:
                    continue
                _validate_extension_dependency(
                    extension=extension,
                    dependency=dependency,
                    label_extension_map=available_label_extension_map,
                )
        except ExtensionDependencyError as exc:
            skipped_extensions.append((extension, exc))
            failed_labels.add(label)
    invalid_labels |= failed_labels
    for label in invalid_labels:
        candidate_label_extension_map.pop(label, None)

    # The batch labels each remaining extension depends on. Each one is either
    # skipped or still a candidate.
    label_dependency_labels_map = {
        label: {
            dependency.name
            for dependency in extension.extension_dependencies
            if dependency.name not in already_loaded_label_extension_map
        }
        for label, extension in candidate_label_extension_map.items()
    }

    # Skip the dependents of skipped extensions, and their dependents in turn.
    label_dependent_labels_map: dict[str, set[str]] = {}
    for label, dependency_labels in label_dependency_labels_map.items():
        for dependency_label in dependency_labels:
            label_dependent_labels_map.setdefault(dependency_label, set()).add(label)
    invalid_label_queue = collections.deque(sorted(invalid_labels))
    while invalid_label_queue:
        invalid_label = invalid_label_queue.popleft()
        for dependent_label in sorted(
            label_dependent_labels_map.get(invalid_label, ())
        ):
            if dependent_label not in candidate_label_extension_map:
                continue
            dependent_extension = candidate_label_extension_map.pop(dependent_label)
            skipped_extensions.append(
                (
                    dependent_extension,
                    ExtensionDependsOnInvalidExtensionDependencyError(
                        extension_str=str(dependent_extension),
                        invalid_dependency=invalid_label,
                    ),
                )
            )
            invalid_label_queue.append(dependent_label)

    # Sort the remaining extensions. An extension in a cycle, or that depends on
    # one, never becomes ready: those are skipped and the rest still load.
    topological_sorter: graphlib.TopologicalSorter[str] = graphlib.TopologicalSorter()
    for label in sorted(candidate_label_extension_map):
        topological_sorter.add(label, *sorted(label_dependency_labels_map[label]))
    # `prepare` raises when it finds a cycle, but the nodes that do not depend on
    # one can still be taken with `get_ready`.
    with contextlib.suppress(graphlib.CycleError):
        topological_sorter.prepare()
    ordered_labels: list[str] = []
    if get_priority is None:
        # Everything that is ready at the same point is taken in label order, then what
        # that made ready is taken in its turn.
        while topological_sorter.is_active():
            ready_labels = sorted(topological_sorter.get_ready())
            if not ready_labels:
                break
            ordered_labels.extend(ready_labels)
            topological_sorter.done(*ready_labels)
    else:
        # Taking a whole wave at once would put an independent extension of a later
        # kind before one that a member of the wave made ready (an event hook that
        # depends on a listener would come after an unrelated plugin). So the ready
        # extension with the lowest (priority, label) is taken alone, and what it makes
        # ready is considered before the rest.
        ready_pool: list[str] = []
        while topological_sorter.is_active():
            ready_pool.extend(topological_sorter.get_ready())
            if not ready_pool:
                break
            next_label = min(
                ready_pool,
                key=lambda label: (
                    get_priority(candidate_label_extension_map[label]),
                    label,
                ),
            )
            ready_pool.remove(next_label)
            ordered_labels.append(next_label)
            topological_sorter.done(next_label)

    blocked_labels = set(candidate_label_extension_map) - set(ordered_labels)
    for label in sorted(blocked_labels):
        extension = candidate_label_extension_map[label]
        dependency_cycle = _find_dependency_cycle(
            label=label,
            label_dependency_labels_map=label_dependency_labels_map,
            blocked_labels=blocked_labels,
        )
        if dependency_cycle is not None:
            skipped_extensions.append(
                (
                    extension,
                    ExtensionDependencyCycleError(
                        extension_str=str(extension),
                        dependency_cycle=" -> ".join(dependency_cycle),
                    ),
                )
            )
        else:
            # Not in a cycle itself, so it waits on a blocked dependency.
            skipped_extensions.append(
                (
                    extension,
                    ExtensionDependsOnInvalidExtensionDependencyError(
                        extension_str=str(extension),
                        invalid_dependency=min(
                            label_dependency_labels_map[label] & blocked_labels
                        ),
                    ),
                )
            )

    return [
        candidate_label_extension_map[label] for label in ordered_labels
    ], skipped_extensions


def _validate_extension_dependency(
    extension: Any,
    dependency: requirements.Requirement,
    label_extension_map: dict[str, Any],
) -> None:
    # Check dependency exists
    if dependency.name not in label_extension_map:
        raise ExtensionDependencyNotFoundError(
            extension_str=str(extension),
            missing_dependency=dependency.name,
        ) from None
    dependency_version = label_extension_map[dependency.name].version
    if dependency_version and dependency_version not in dependency.specifier:
        raise IncompatibleExtensionDependencyVersionError(
            extension_str=str(extension),
            incompatible_dependency=dependency.name,
            required_version=str(dependency.specifier),
            installed_version=str(dependency_version),
        ) from None


def _find_dependency_cycle(
    label: str,
    label_dependency_labels_map: dict[str, set[str]],
    blocked_labels: set[str],
) -> list[str] | None:
    # Breadth-first search from `label` along its dependencies back to `label`, so
    # the cycle found is a shortest one. Returns the labels on it, starting and
    # ending with `label`, or `None` when `label` is not in a cycle.
    previous_labels: dict[str, str] = {}
    label_queue = collections.deque([label])
    while label_queue:
        current_label = label_queue.popleft()
        for dependency_label in sorted(
            label_dependency_labels_map[current_label] & blocked_labels
        ):
            if dependency_label == label:
                cycle = [label, current_label]
                while cycle[-1] != label:
                    cycle.append(previous_labels[cycle[-1]])
                return cycle[::-1]
            if dependency_label not in previous_labels:
                previous_labels[dependency_label] = current_label
                label_queue.append(dependency_label)
    return None
