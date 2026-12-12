import collections
import contextlib
import graphlib
import importlib.metadata
import json
import os
import pathlib
import sys
import tomllib
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

import packaging.requirements as requirements
import packaging.version as version
from loguru import logger
from pydantic import ValidationError

from consortium.framework._core.extensions import (
    ExtensionMetadata,
)
from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyError,
    ExtensionLoadingError,
)
from consortium.server.extension_discovery import (
    MANIFEST_FILE_NAME,
    find_extension_manifests,
    find_hidden_extension_manifests,
)
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils import format_validation_error

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


# Default base service that loads extensions from directories. Expects to
# load a single extension from each directory. What differs per kind of extension
# (manifest type, entry point base class, exception set, assembly) comes from the
# `ExtensionKind` it is built with.
class ExtensionLoaderService[EntryT: ExtensionMetadata, LoadedT]:
    @property
    def kind(self) -> ExtensionKind[EntryT, LoadedT]:
        return self._kind

    def __init__(
        self,
        kind: ExtensionKind[EntryT, LoadedT],
        release_service: ReleaseService,
        paths_service: PathsService,
        get_extension_services: Callable[[], ExtensionServices],
    ) -> None:
        self._kind = kind
        self._consortium_root = paths_service.consortium_root
        self._release = release_service.release
        self._get_extension_services = get_extension_services
        self._logger = logger.bind(
            # Named per kind (PluginLoaderService, ...), as the per-kind loaders were.
            logger_name=f"{type(kind).__name__.removesuffix('Kind')}LoaderService",
            logger_type=LoggerType.SERVICE_LOGGER,
        )

    @staticmethod
    def _get_manifest_json_file_path(
        extension_directory: pathlib.Path,
    ) -> pathlib.Path:
        return extension_directory / MANIFEST_FILE_NAME

    def _validate_manifest_json_file(
        self,
        extension_directory: pathlib.Path,
        manifest_file_path: pathlib.Path,
    ) -> ExtensionManifestModel:
        manifest = read_extension_manifest(
            extension_directory=extension_directory,
            manifest_file_path=manifest_file_path,
            exceptions=self._kind.exceptions,
        )

        if manifest.type is not None and manifest.type != self._kind.manifest_type:
            raise self._kind.exceptions.invalid_manifest_file_schema(
                extension_directory=str(extension_directory),
                json_schema_error_message=(
                    f"Extension type '{manifest.type}' does not match expected "
                    f"type '{self._kind.manifest_type}'"
                ),
            )

        return manifest

    @staticmethod
    def _validate_extension_enabled(
        enabled: bool,
        ignore_enabled_extension_flag: bool,
    ) -> bool:
        # Check if the extension project is enabled or not.
        if not enabled and not ignore_enabled_extension_flag:
            return False
        return True

    @staticmethod
    def _get_pyproject_toml_file_path(
        extension_directory: pathlib.Path,
    ) -> pathlib.Path:
        return extension_directory / "pyproject.toml"

    def _validate_pyproject_toml_file_third_party_dependencies(
        self,
        extension_directory: pathlib.Path,
        pyproject_filepath: pathlib.Path,
    ) -> set[requirements.Requirement]:
        # Check for any third party dependencies declared by the extension. If they exist
        # check that they are importable and of the correct version before finally
        # loading the entire extension in.
        if pyproject_filepath.exists():
            try:
                # The encoding is pinned because TOML mandates UTF-8. Left to the
                # platform default, an extension's `pyproject.toml` written as UTF-8
                # would be decoded as whatever the locale encoding happens to be
                # (cp1252 on Windows), so any non-ASCII character in it, an accented
                # author name for example, either fails to parse or silently yields
                # mojibake in the parsed values.
                with pyproject_filepath.open(
                    "r", encoding="utf-8"
                ) as pyproject_toml_file:
                    pyproject_toml = tomllib.loads(pyproject_toml_file.read())
            # A file whose bytes are not valid UTF-8 is not a valid TOML file, so it is
            # reported through the same error rather than leaking a raw
            # `UnicodeDecodeError` out of the loader.
            except tomllib.TOMLDecodeError, UnicodeDecodeError:
                raise self._kind.exceptions.invalid_pyproject_file_toml(
                    extension_directory=str(extension_directory),
                ) from None
            dependency_entries = pyproject_toml.get("project", {}).get(
                "dependencies",
                [],
            )
        else:
            dependency_entries = []

        dependencies = set()
        for entry in dependency_entries:
            try:
                # Check dependency entry is valid
                dependency = requirements.Requirement(entry)
                # Check dependency exists and is a compatible version without importing
                # the module.
                dependency_version = importlib.metadata.version(dependency.name)
                if dependency_version not in dependency.specifier:
                    raise self._kind.exceptions.incompatible_third_party_dependency_version(
                        extension_directory=str(extension_directory),
                        third_party_dependency_name=dependency.name,
                        required_version=str(dependency.specifier),
                        installed_version=dependency_version,
                    )
                dependencies.add(dependency)
            except importlib.metadata.PackageNotFoundError:
                raise self._kind.exceptions.third_party_dependency_not_found(
                    extension_directory=str(extension_directory),
                    third_party_dependency_name=dependency.name,
                ) from None
            except requirements.InvalidRequirement:
                raise self._kind.exceptions.invalid_pyproject_file_dependency(
                    extension_directory=str(extension_directory),
                    invalid_dependency_entry=entry,
                ) from None
        return dependencies

    @staticmethod
    def _attach_third_party_dependencies_to_extension_class(
        extension_class: type[EntryT],
        dependencies: set[requirements.Requirement],
    ) -> type[EntryT]:
        extension_class.third_party_dependencies = dependencies
        return extension_class

    def _validate_extension_directory_structure(
        self,
        extension_directory: pathlib.Path,
        extension_module: str,
        extension_symbol: str,
    ) -> type[EntryT]:
        # Check for a valid extension directory structure as specified by the manifest
        # file.
        extension_file = pathlib.Path(
            extension_directory,
            *extension_module.split("."),
        )
        # Append .py suffix
        extension_file = extension_file.parent / (extension_file.name + ".py")

        # Check if the file exists first, don't try-catch for `ImportError` because
        # these can be raised by missing third party dependencies instead of a missing
        # extension file.
        if not extension_file.exists():
            raise self._kind.exceptions.entry_point_module_not_found(
                entry_point_module=str(extension_file),
                extension_directory=str(extension_directory),
            )

        # Check for valid symbol names in the required extension project file. An
        # extension directory outside `consortium_root` (reachable via the un-routed
        # public methods) makes `relative_to` raise, so it is treated as a missing
        # entry point rather than aborting the whole load.
        try:
            extension_module_path = ".".join(
                extension_file.relative_to(self._consortium_root).parts
            )[: -len(".py")]
            extension_package_path = ".".join(
                extension_directory.relative_to(self._consortium_root).parts
            )
        except ValueError:
            raise self._kind.exceptions.entry_point_module_not_found(
                entry_point_module=str(extension_file),
                extension_directory=str(extension_directory),
            ) from None

        # Import every module of the extension afresh, so that a reload picks up
        # changes to all of its files, not only to the entry point module.
        self._evict_extension_modules(
            extension_directory=extension_directory,
            extension_package_path=extension_package_path,
            extension_module_path=extension_module_path,
        )
        importlib.invalidate_caches()

        # Check for exceptions that occur during import
        try:
            extension_module = importlib.import_module(extension_module_path)
        # Domain framework errors (e.g. a build step overriding a final method) are
        # raised via __init_subclass__ at class definition time, which fires during
        # import. Re-raise them directly so callers receive the precise domain error.
        except self._kind.framework_error as exc:
            raise exc from None
        # This should only catch errors that are not related to the extension project.
        except Exception as exc:
            raise self._kind.exceptions.internal_error(
                extension_directory=str(extension_directory),
                internal_error_message=str(exc),
            ) from None

        # Check to see if the symbol exists in the module
        try:
            extension_class = getattr(
                extension_module,
                extension_symbol,
            )
            return extension_class
        except AttributeError:
            raise self._kind.exceptions.symbol_not_found(
                entry_point_symbol=extension_symbol,
                extension_directory=str(extension_directory),
                entry_point_module=str(extension_file),
            ) from None

    @staticmethod
    def _evict_extension_modules(
        extension_directory: pathlib.Path,
        extension_package_path: str,
        extension_module_path: str,
    ) -> None:
        # Removes every module imported from the extension's directory from
        # `sys.modules`: the extension's package and everything below it, and any
        # module whose file is in the directory but was imported under another name
        # (for example after the extension put its directory on `sys.path`). Objects
        # that already hold the old modules keep them. Only the entry point module is
        # removed when the extension directory is `consortium_root` itself, which has
        # no package of its own and holds every other module.
        if not extension_package_path:
            sys.modules.pop(extension_module_path, None)
            return
        directory = os.path.normcase(os.path.abspath(extension_directory))

        def is_in_directory(module: object) -> bool:
            try:
                # A namespace package has no file, only its search path.
                module_paths = [getattr(module, "__file__", None)]
                module_paths.extend(getattr(module, "__path__", None) or ())
            except Exception:
                # An unusual module object, such as a lazy module or one with a
                # `__getattr__`, is left alone if its paths cannot be read.
                return False
            for path in module_paths:
                if not isinstance(path, str):
                    continue
                path = os.path.normcase(os.path.abspath(path))
                if path == directory or path.startswith(directory + os.sep):
                    return True
            return False

        prefix = extension_package_path + "."
        for module_name, module in list(sys.modules.items()):
            if (
                module_name == extension_package_path
                or module_name.startswith(prefix)
                or is_in_directory(module)
            ):
                del sys.modules[module_name]

    @staticmethod
    def _get_extension_framework_version_compatibility(
        extension_class: type[EntryT],
    ) -> version.Version:
        return extension_class.compatible_framework_version

    def _validate_extension_framework_version_compatibility(
        self,
        extension_class: type[EntryT],
    ) -> None:
        extension_framework_version = (
            self._get_extension_framework_version_compatibility(
                extension_class=extension_class,
            )
        )
        # Check the extension's framework version compatibility if not specified, assume
        # it is compatible.
        if (
            extension_framework_version
            and version.Version(self._release.version)
            not in extension_framework_version
        ):
            raise self._kind.exceptions.incompatible_framework_version(
                extension_str=str(extension_class),
                required_version=str(
                    extension_class.compatible_framework_version,
                ),
                current_version=self._release.version,
            )

    def _validate_extension_class(
        self,
        extension_class: type,
        extension_directory: pathlib.Path,
        extension_symbol: str,
    ) -> EntryT:
        # Check for correct inheritance and instantiation of classes.
        if not issubclass(extension_class, self._kind.entry_point_type):
            raise self._kind.exceptions.interface_error(
                extension_directory=str(extension_directory),
                entry_point_symbol=extension_symbol,
            )
        extension_services = self._get_extension_services()
        previous_services = getattr(extension_class, "_services", None)
        extension_class._services = extension_services
        try:
            extension_object = extension_class()
        # Same reasoning as import: domain errors raised during instantiation are
        # precise and meaningful, not loader failures, so they must not be wrapped.
        except self._kind.framework_error as exc:
            raise exc from None
        except Exception as exc:
            raise self._kind.exceptions.internal_error(
                extension_directory=str(extension_directory),
                internal_error_message=str(exc),
            ) from None
        finally:
            extension_class._services = previous_services
        extension_object._services = extension_services
        return extension_object

    def get_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> LoadedT | None:
        manifest = self._validate_manifest_json_file(
            extension_directory=directory,
            manifest_file_path=self._get_manifest_json_file_path(
                extension_directory=directory,
            ),
        )
        extension_module, extension_symbol = manifest.entry_point.split(":", 1)
        if not self._validate_extension_enabled(
            enabled=manifest.enabled,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        ):
            return None
        dependencies = self._validate_pyproject_toml_file_third_party_dependencies(
            extension_directory=directory,
            pyproject_filepath=self._get_pyproject_toml_file_path(
                extension_directory=directory,
            ),
        )
        extension_class = self._validate_extension_directory_structure(
            extension_directory=directory,
            extension_module=extension_module,
            extension_symbol=extension_symbol,
        )
        extension_class = self._attach_third_party_dependencies_to_extension_class(
            extension_class=extension_class,
            dependencies=dependencies,
        )
        self._validate_extension_framework_version_compatibility(
            extension_class=extension_class,
        )
        extension_object = self._validate_extension_class(
            extension_class=extension_class,
            extension_directory=directory,
            extension_symbol=extension_symbol,
        )
        return self._kind.assemble(extension_object)

    def find_extension_directories(
        self,
        directory: pathlib.Path,
    ) -> list[pathlib.Path]:
        """Finds the root directory of every extension under a directory.

        Warns about each extension hidden inside another extension's directory, which
        discovery never loads.

        Raises:
            OSError: If `directory`, or a directory under it, cannot be read.
        """
        extension_directories = [
            manifest_path.parent
            for manifest_path in find_extension_manifests(directory=directory)
        ]
        for extension_directory in extension_directories:
            for hidden_manifest_path in find_hidden_extension_manifests(
                extension_directory=extension_directory
            ):
                self._logger.warning(
                    "Did not load the extension at '{}' because it is inside the "
                    "extension at '{}', and nothing inside an extension is loaded as an "
                    "extension of its own. Move it out of that directory to load it.",
                    str(hidden_manifest_path.parent),
                    str(extension_directory),
                )
        return extension_directories

    def get_all_extensions_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> tuple[
        list[LoadedT],
        list[pathlib.Path],
        list[tuple[pathlib.Path, ExtensionLoadingError]],
    ]:
        extension_directory_paths = self.find_extension_directories(directory=directory)
        retrieved_extensions = []
        skipped_extensions = []
        errored_extensions = []
        for directory in extension_directory_paths:
            try:
                extension = self.get_extension_from_directory(
                    directory=directory,
                    ignore_enabled_extension_flag=ignore_enabled_extension_flag,
                )
                if extension:
                    retrieved_extensions.append(extension)
                else:
                    skipped_extensions.append(directory)
            except (
                ExtensionLoadingError,
                ExtensionConfigurationError,
                ExtensionDependencyError,
            ) as exc:
                errored_extensions.append((directory, exc))
            # Domain framework errors escape the Extension*Error hierarchy entirely,
            # so they need a separate clause to be collected rather than crashing
            # the batch load.
            except self._kind.framework_error as exc:
                errored_extensions.append((directory, exc))
            # Any other unexpected error is contained to its own extension so one bad
            # extension cannot abort loading the rest.
            except Exception as exc:
                errored_extensions.append(
                    (
                        directory,
                        self._kind.exceptions.internal_error(
                            extension_directory=str(directory),
                            internal_error_message=str(exc),
                        ),
                    )
                )
        return retrieved_extensions, skipped_extensions, errored_extensions

    def validate_extension_extension_dependencies(
        self,
        extension: LoadedT,
        registered_extensions: list[LoadedT],
    ) -> bool:
        label_registered_extension_map = {
            registered_extension.label: registered_extension
            for registered_extension in registered_extensions
        }
        for dependency in extension.extension_dependencies:
            self._validate_extension_dependency(
                extension=extension,
                dependency=dependency,
                label_extension_map=label_registered_extension_map,
            )
        return True

    def _validate_extension_dependency(
        self,
        extension: LoadedT,
        dependency: requirements.Requirement,
        label_extension_map: dict[str, Any],
    ) -> None:
        _validate_extension_dependency(
            extension=extension,
            dependency=dependency,
            label_extension_map=label_extension_map,
            exceptions=self._kind.exceptions,
        )

    def resolve_extension_load_order(
        # TODO: abstract load order across plugins listeners event hooks and generators.
        #  ie an event hook depends on a listener and a plugin to be installed. Keep as
        #  `Any` for now
        self,
        extensions: list[LoadedT],
        already_loaded_extensions: list[Any],
    ) -> tuple[
        list[LoadedT],
        list[tuple[LoadedT, ExtensionDependencyError]],
    ]:
        """Works out the order to load a batch of extensions in, skipping the ones that can't load.

        See `resolve_extension_load_order` (the module function) for the rules. Every
        error is raised from this loader's kind.

        Args:
            extensions: The extensions to load.
            already_loaded_extensions: The extensions that are already loaded.

        Returns:
            The extensions to load, in load order, and each skipped extension with the
            reason it was skipped.
        """
        return resolve_extension_load_order(
            extensions=extensions,
            already_loaded_extensions=already_loaded_extensions,
            get_exceptions=lambda extension: self._kind.exceptions,
        )

    @staticmethod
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


def resolve_extension_load_order[LoadedT](
    # TODO: abstract load order across plugins listeners event hooks and generators.
    #  ie an event hook depends on a listener and a plugin to be installed. Keep as
    #  `Any` for now
    extensions: list[LoadedT],
    already_loaded_extensions: list[Any],
    get_exceptions: Callable[[Any], ExtensionLoadingExceptions],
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
        get_exceptions: Returns the exception set an extension's errors are raised
            from. A loader of one kind returns its kind's set for every extension; a
            batch of several kinds returns each extension's own, so an extension is
            skipped with an error of its own kind.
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
                        get_exceptions(extension).conflicting_label(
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
                        get_exceptions(extension).conflicting_label(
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
                    exceptions=get_exceptions(extension),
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
                    get_exceptions(
                        dependent_extension
                    ).depends_on_invalid_extension_dependency(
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
        dependency_cycle = ExtensionLoaderService._find_dependency_cycle(
            label=label,
            label_dependency_labels_map=label_dependency_labels_map,
            blocked_labels=blocked_labels,
        )
        if dependency_cycle is not None:
            skipped_extensions.append(
                (
                    extension,
                    get_exceptions(extension).dependency_cycle(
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
                    get_exceptions(extension).depends_on_invalid_extension_dependency(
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
    exceptions: ExtensionLoadingExceptions,
) -> None:
    # Check dependency exists
    if dependency.name not in label_extension_map:
        raise exceptions.extension_dependency_not_found(
            extension_str=str(extension),
            missing_dependency=dependency.name,
        ) from None
    dependency_version = label_extension_map[dependency.name].version
    if dependency_version and dependency_version not in dependency.specifier:
        raise exceptions.incompatible_extension_dependency_version(
            extension_str=str(extension),
            incompatible_dependency=dependency.name,
            required_version=str(dependency.specifier),
            installed_version=str(dependency_version),
        ) from None


def read_extension_manifest(
    extension_directory: pathlib.Path,
    manifest_file_path: pathlib.Path,
    exceptions: ExtensionLoadingExceptions,
) -> ExtensionManifestModel:
    """Reads and validates an extension's manifest file.

    A function of its own, taking the exceptions to raise, so a caller that does not
    know the extension's kind yet can read the manifest to find it, and report the
    errors with the generic extension exceptions.

    Args:
        extension_directory: The extension's root directory, for error messages.
        manifest_file_path: The manifest file.
        exceptions: The exception set to raise the manifest errors from.

    Returns:
        The validated manifest.

    Raises:
        ExtensionManifestFileNotFoundError: If the manifest file does not exist.
        InvalidExtensionManifestFileJSONError: If it is not valid JSON.
        InvalidExtensionManifestFileSchemaError: If it does not follow the schema.
            Each is the class `exceptions` holds for it.
    """
    try:
        with manifest_file_path.open("r", encoding="utf-8") as manifest_file:
            manifest_json = json.load(manifest_file)
        return ExtensionManifestModel.model_validate(manifest_json)
    except FileNotFoundError:
        raise exceptions.manifest_file_not_found(
            extension_directory=str(extension_directory),
        ) from None
    except json.JSONDecodeError:
        raise exceptions.invalid_manifest_file_json(
            extension_directory=str(extension_directory),
        ) from None
    except ValidationError as exc:
        raise exceptions.invalid_manifest_file_schema(
            extension_directory=str(extension_directory),
            json_schema_error_message=format_validation_error(exc),
        ) from None
