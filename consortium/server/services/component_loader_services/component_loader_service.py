import graphlib
import importlib.metadata
import json
import pathlib
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import jsonschema
import packaging.requirements as requirements
import packaging.version as version
from pydantic import JsonValue

from consortium.framework._core.components import ComponentMetadata
from consortium.framework._core.framework_exceptions.components_framework_exceptions import (
    ComponentConfigurationError,
)
from consortium.server.exceptions.service_exceptions.components_service_exceptions import (
    ComponentAlreadyRegisteredError,
    ComponentDependencyError,
    ComponentDependencyNotFoundError,
    ComponentDependsOnInvalidComponentDependencyError,
    ComponentEntryPointModuleNotFoundError,
    ComponentInterfaceError,
    ComponentLoadingError,
    ComponentManifestFileNotFoundError,
    ComponentNotFoundError,
    ComponentSymbolNotFoundError,
    DuplicateComponentLabelError,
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
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService

if TYPE_CHECKING:
    from consortium.server.server_services import ComponentServices


# A per-domain set of exception classes raised across the component loading and registry
# pipeline. The shared loader and registry raise from this set (via self._exceptions.<slot>)
# so a domain (plugins, event hooks, listener profiles, agent profiles) can surface its own
# exception types directly, without a downstream remapping layer converting generic
# component errors into domain errors.
#
# Every slot defaults to the generic component exception, so a domain that does not override
# a slot transparently raises the generic type and behaves exactly as it would have before an
# exception set was introduced. A domain opts in by constructing a ComponentExceptions with
# the slots it wants replaced by its own subclasses.
@dataclass(frozen=True)
class ComponentLoadingExceptions:
    manifest_file_not_found: type[ComponentManifestFileNotFoundError] = (
        ComponentManifestFileNotFoundError
    )
    invalid_manifest_file_json: type[InvalidComponentManifestFileJSONError] = (
        InvalidComponentManifestFileJSONError
    )
    invalid_manifest_file_schema: type[InvalidComponentManifestFileSchemaError] = (
        InvalidComponentManifestFileSchemaError
    )
    invalid_pyproject_file_toml: type[InvalidComponentPyProjectFileTOMLError] = (
        InvalidComponentPyProjectFileTOMLError
    )
    invalid_pyproject_file_dependency: type[
        InvalidComponentPyProjectFileDependencyError
    ] = InvalidComponentPyProjectFileDependencyError
    third_party_dependency_not_found: type[ThirdPartyDependencyNotFoundError] = (
        ThirdPartyDependencyNotFoundError
    )
    incompatible_third_party_dependency_version: type[
        IncompatibleThirdPartyDependencyVersionError
    ] = IncompatibleThirdPartyDependencyVersionError
    entry_point_module_not_found: type[ComponentEntryPointModuleNotFoundError] = (
        ComponentEntryPointModuleNotFoundError
    )
    symbol_not_found: type[ComponentSymbolNotFoundError] = ComponentSymbolNotFoundError
    interface_error: type[ComponentInterfaceError] = ComponentInterfaceError
    internal_error: type[InternalComponentError] = InternalComponentError
    incompatible_framework_version: type[IncompatibleComponentFrameworkVersionError] = (
        IncompatibleComponentFrameworkVersionError
    )
    component_dependency_not_found: type[ComponentDependencyNotFoundError] = (
        ComponentDependencyNotFoundError
    )
    incompatible_component_dependency_version: type[
        IncompatibleComponentDependencyVersionError
    ] = IncompatibleComponentDependencyVersionError
    depends_on_invalid_component_dependency: type[
        ComponentDependsOnInvalidComponentDependencyError
    ] = ComponentDependsOnInvalidComponentDependencyError
    not_found: type[ComponentNotFoundError] = ComponentNotFoundError
    already_registered: type[ComponentAlreadyRegisteredError] = (
        ComponentAlreadyRegisteredError
    )
    duplicate_label: type[DuplicateComponentLabelError] = DuplicateComponentLabelError


# Default base service that loads components from directories. Expects to
# load a single component from each directory.
class ComponentLoaderService[Component: ComponentMetadata]:
    _component_type: type[Component]
    # Domain-specific framework error(s) that can surface during import or
    # instantiation of a component. These are distinct from Component*Error, which
    # describes failures in the loader infrastructure itself (missing manifest,
    # bad entry point, etc.). Domain errors originate in the implementation being
    # loaded and carry their own precise semantics, so they must be re-raised
    # directly rather than wrapped as InternalComponentError.
    _component_framework_error: type[Exception] | tuple[type[Exception], ...]
    _manifest_json_schema: dict[str, JsonValue]
    # The set of exception classes this loader (and its registry) raise. Defaults to the
    # generic component exceptions; a domain loader overrides slots with its own subclasses
    # so domain errors are raised directly instead of being remapped downstream.
    _component_exceptions: ComponentLoadingExceptions = ComponentLoadingExceptions()

    def __init__(
        self,
        release_service: ReleaseService,
        paths_service: PathsService,
        get_component_services: Callable[[], ComponentServices],
    ) -> None:
        self._consortium_root = paths_service.consortium_root
        self._release = release_service.release
        self._get_component_services = get_component_services

    @staticmethod
    def _get_manifest_json_file_path(
        component_directory: pathlib.Path,
    ) -> pathlib.Path:
        return component_directory / "manifest.json"

    def _validate_manifest_json_file(
        self,
        component_directory: pathlib.Path,
        manifest_file_path: pathlib.Path,
        manifest_json_schema: dict[str, Any],
    ) -> dict[str, Any]:
        # Check if the manifest file exists and follows the correct JSON schema.
        try:
            with manifest_file_path.open(
                "r",
            ) as component_project_manifest_file:
                manifest_json = json.load(component_project_manifest_file)
                jsonschema.validate(
                    manifest_json,
                    manifest_json_schema,
                )
                return manifest_json
        except FileNotFoundError:
            raise self._component_exceptions.manifest_file_not_found(
                component_directory=str(component_directory),
            ) from None
        except json.JSONDecodeError:
            raise self._component_exceptions.invalid_manifest_file_json(
                component_directory=str(component_directory),
            ) from None
        except jsonschema.ValidationError as exc:
            raise self._component_exceptions.invalid_manifest_file_schema(
                component_directory=str(component_directory),
                json_schema_error_message=exc.message,
            ) from None

    @staticmethod
    def _get_enabled_status_from_manifest_json(
        manifest_json: dict[str, Any],
    ) -> bool:
        return manifest_json["enabled"]

    @staticmethod
    def _validate_component_enabled(
        enabled: bool,
        ignore_enabled_component_flag: bool,
    ) -> bool:
        # Check if the component project is enabled or not.
        if not enabled and not ignore_enabled_component_flag:
            return False
        return True

    def _get_entry_point_from_manifest_json(
        self,
        component_directory: pathlib.Path,
        manifest_json: dict[str, Any],
    ) -> tuple[str, str]:
        entry_point = manifest_json["entry_point"]
        if ":" not in entry_point:
            raise self._component_exceptions.invalid_manifest_file_schema(
                component_directory=str(component_directory),
                json_schema_error_message=(
                    "The 'entry_point' field must be in the format "
                    "'module_path:SymbolName'"
                ),
            )
        component_module, component_symbol = entry_point.split(":", 1)
        # The module path is turned into a filesystem path under the component
        # directory, so require every dotted part and the symbol to be a plain Python
        # identifier. This keeps the resolved file lexically inside the component dir
        # (no "/", drive letter or "..") without a `.resolve()` that would break
        # symlinked plugin dirs.
        module_parts = component_module.split(".")
        if not all(part.isidentifier() for part in module_parts) or (
            not component_symbol.isidentifier()
        ):
            raise self._component_exceptions.invalid_manifest_file_schema(
                component_directory=str(component_directory),
                json_schema_error_message=(
                    "The 'entry_point' module path and symbol must be valid Python "
                    "identifiers in the format 'module_path:SymbolName'"
                ),
            )
        return component_module, component_symbol

    @staticmethod
    def _get_pyproject_toml_file_path(
        component_directory: pathlib.Path,
    ) -> pathlib.Path:
        return component_directory / "pyproject.toml"

    def _validate_pyproject_toml_file_third_party_dependencies(
        self,
        component_directory: pathlib.Path,
        pyproject_filepath: pathlib.Path,
    ) -> set[requirements.Requirement]:
        # Check for any third party dependencies declared by the component. If they exist
        # check that they are importable and of the correct version before finally
        # loading the entire component in.
        if pyproject_filepath.exists():
            try:
                # The encoding is pinned because TOML mandates UTF-8. Left to the
                # platform default, a component's `pyproject.toml` written as UTF-8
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
                raise self._component_exceptions.invalid_pyproject_file_toml(
                    component_directory=str(component_directory),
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
                    raise self._component_exceptions.incompatible_third_party_dependency_version(
                        component_directory=str(component_directory),
                        third_party_dependency_name=dependency.name,
                        required_version=str(dependency.specifier),
                        installed_version=dependency_version,
                    )
                dependencies.add(dependency)
            except importlib.metadata.PackageNotFoundError:
                raise self._component_exceptions.third_party_dependency_not_found(
                    component_directory=str(component_directory),
                    third_party_dependency_name=dependency.name,
                ) from None
            except requirements.InvalidRequirement:
                raise self._component_exceptions.invalid_pyproject_file_dependency(
                    component_directory=str(component_directory),
                    invalid_dependency_entry=entry,
                ) from None
        return dependencies

    @staticmethod
    def _attach_third_party_dependencies_to_component_class(
        component_class: type[Component],
        dependencies: set[requirements.Requirement],
    ) -> type[Component]:
        component_class.third_party_dependencies = dependencies
        return component_class

    def _validate_component_directory_structure(
        self,
        component_directory: pathlib.Path,
        component_module: str,
        component_symbol: str,
    ) -> type[Component]:
        # Check for a valid component directory structure as specified by the manifest
        # file.
        component_file = pathlib.Path(
            component_directory,
            *component_module.split("."),
        )
        # Append .py suffix
        component_file = component_file.parent / (component_file.name + ".py")

        # Check if the file exists first, don't try-catch for `ImportError` because
        # these can be raised by missing third party dependencies instead of a missing
        # component file.
        if not component_file.exists():
            raise self._component_exceptions.entry_point_module_not_found(
                entry_point_module=str(component_file),
                component_directory=str(component_directory),
            )

        # Check for valid symbol names in the required component project file. A
        # component directory outside `consortium_root` (reachable via the un-routed
        # public methods) makes `relative_to` raise, so it is treated as a missing
        # entry point rather than aborting the whole load.
        try:
            component_module_path = ".".join(
                component_file.relative_to(self._consortium_root).parts
            )[: -len(".py")]
        except ValueError:
            raise self._component_exceptions.entry_point_module_not_found(
                entry_point_module=str(component_file),
                component_directory=str(component_directory),
            ) from None

        # Check for exceptions that occur during import
        try:
            # Check to see if the module was already imported, if so reload it to get
            # latest changes.
            if component_module_path in sys.modules:
                component_module = importlib.reload(
                    sys.modules[component_module_path],
                )
            else:
                component_module = importlib.import_module(component_module_path)
        # Domain framework errors (e.g. a build step overriding a final method) are
        # raised via __init_subclass__ at class definition time, which fires during
        # import. Re-raise them directly so callers receive the precise domain error.
        except self._component_framework_error as exc:
            raise exc from None
        # This should only catch errors that are not related to the component project.
        except Exception as exc:
            raise self._component_exceptions.internal_error(
                component_directory=str(component_directory),
                internal_error_message=str(exc),
            ) from None

        # Check to see if the symbol exists in the module
        try:
            component_class = getattr(
                component_module,
                component_symbol,
            )
            return component_class
        except AttributeError:
            raise self._component_exceptions.symbol_not_found(
                entry_point_symbol=component_symbol,
                component_directory=str(component_directory),
                entry_point_module=str(component_file),
            ) from None

    @staticmethod
    def _get_component_framework_version_compatibility(
        component_class: type[Component],
    ) -> version.Version:
        return component_class.compatible_framework_version

    def _validate_component_framework_version_compatibility(
        self,
        component_class: type[Component],
    ) -> None:
        component_framework_version = (
            self._get_component_framework_version_compatibility(
                component_class=component_class,
            )
        )
        # Check the component's framework version compatibility if not specified, assume
        # it is compatible.
        if (
            component_framework_version
            and version.Version(self._release.version)
            not in component_framework_version
        ):
            raise self._component_exceptions.incompatible_framework_version(
                component_str=str(component_class),
                required_version=str(
                    component_class.compatible_framework_version,
                ),
                current_version=self._release.version,
            )

    def _validate_component_class(
        self,
        component_class: type,
        component_directory: pathlib.Path,
        component_symbol: str,
    ) -> Component:
        # Check for correct inheritance and instantiation of classes.
        if not issubclass(component_class, self._component_type):
            raise self._component_exceptions.interface_error(
                component_directory=str(component_directory),
                entry_point_symbol=component_symbol,
            )
        component_services = self._get_component_services()
        previous_services = getattr(component_class, "_services", None)
        component_class._services = component_services
        try:
            component_object = component_class()
        # Same reasoning as import: domain errors raised during instantiation are
        # precise and meaningful, not loader failures, so they must not be wrapped.
        except self._component_framework_error as exc:
            raise exc from None
        except Exception as exc:
            raise self._component_exceptions.internal_error(
                component_directory=str(component_directory),
                internal_error_message=str(exc),
            ) from None
        finally:
            component_class._services = previous_services
        component_object._services = component_services
        return component_object

    @staticmethod
    def _assemble_component(
        component_object: Component,
    ) -> Component:
        # Hook to assemble the loaded object once validation is done: profile loaders
        # link and wrap it. This does not validate.
        return component_object

    def get_component_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_component_flag: bool = False,
    ) -> Component | None:
        manifest_json = self._validate_manifest_json_file(
            component_directory=directory,
            manifest_file_path=self._get_manifest_json_file_path(
                component_directory=directory,
            ),
            manifest_json_schema=self._manifest_json_schema,
        )
        enabled = self._get_enabled_status_from_manifest_json(
            manifest_json=manifest_json,
        )
        component_module, component_symbol = self._get_entry_point_from_manifest_json(
            component_directory=directory,
            manifest_json=manifest_json,
        )
        if not self._validate_component_enabled(
            enabled=enabled,
            ignore_enabled_component_flag=ignore_enabled_component_flag,
        ):
            return None
        dependencies = self._validate_pyproject_toml_file_third_party_dependencies(
            component_directory=directory,
            pyproject_filepath=self._get_pyproject_toml_file_path(
                component_directory=directory,
            ),
        )
        component_class = self._validate_component_directory_structure(
            component_directory=directory,
            component_module=component_module,
            component_symbol=component_symbol,
        )
        component_class = self._attach_third_party_dependencies_to_component_class(
            component_class=component_class,
            dependencies=dependencies,
        )
        self._validate_component_framework_version_compatibility(
            component_class=component_class,
        )
        component_object = self._validate_component_class(
            component_class=component_class,
            component_directory=directory,
            component_symbol=component_symbol,
        )
        return self._assemble_component(
            component_object=component_object,
        )

    def get_all_components_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_component_flag: bool = False,
    ) -> tuple[
        list[Component],
        list[pathlib.Path],
        list[tuple[pathlib.Path, ComponentLoadingError]],
    ]:
        # Recursively search through the directory to find all component project
        # folders and returns them.
        component_directory_paths = []
        for path in directory.rglob("*"):
            if path.name != "manifest.json":
                continue
            component_directory_paths.append(path.parent)
        retrieved_components = []
        skipped_components = []
        errored_components = []
        for directory in component_directory_paths:
            try:
                component = self.get_component_from_directory(
                    directory=directory,
                    ignore_enabled_component_flag=ignore_enabled_component_flag,
                )
                if component:
                    retrieved_components.append(component)
                else:
                    skipped_components.append(directory)
            except (
                ComponentLoadingError,
                ComponentConfigurationError,
                ComponentDependencyError,
            ) as exc:
                errored_components.append((directory, exc))
            # Domain framework errors escape the Component*Error hierarchy entirely,
            # so they need a separate clause to be collected rather than crashing
            # the batch load.
            except self._component_framework_error as exc:
                errored_components.append((directory, exc))
            # Any other unexpected error is contained to its own component so one bad
            # component cannot abort loading the rest.
            except Exception as exc:
                errored_components.append(
                    (
                        directory,
                        self._component_exceptions.internal_error(
                            component_directory=str(directory),
                            internal_error_message=str(exc),
                        ),
                    )
                )
        return retrieved_components, skipped_components, errored_components

    def validate_component_component_dependencies(
        self,
        component: Component,
        registered_components: list[Component],
    ) -> bool:
        label_registered_component_map = {
            registered_component.label: registered_component
            for registered_component in registered_components
        }
        for dependency in component.component_dependencies:
            # Check dependency exists
            if dependency.name not in label_registered_component_map:
                raise self._component_exceptions.component_dependency_not_found(
                    component_str=str(component),
                    missing_dependency=dependency.name,
                ) from None
            if (
                label_registered_component_map[dependency.name].version
                and label_registered_component_map[dependency.name].version
                not in dependency.specifier
            ):
                raise self._component_exceptions.incompatible_component_dependency_version(
                    component_str=str(component),
                    incompatible_dependency=dependency.name,
                    required_version=str(dependency.specifier),
                    installed_version=str(
                        label_registered_component_map[dependency.name].version,
                    ),
                ) from None
        return True

    def resolve_component_load_order(
        # TODO: abstract load order across plugins listeners event hooks and generators.
        #  ie an event hook depends on a listener and a plugin to be installed. Keep as
        #  `Any` for now
        self,
        components: list[Component],
        already_loaded_components: list[Any],
    ) -> tuple[
        list[Component],
        list[tuple[Component, ComponentDependencyError]],
    ]:
        already_loaded_label_component_map = {
            component.label: component for component in already_loaded_components
        }
        current_batch_label_component_map = {
            component.label: component for component in components
        }

        # Extract all invalid components that cannot be loaded due to missing or
        # incompatible dependencies first. Run first past to construct DAG from only
        # the valid components.
        skipped_components = []
        valid_component_labels_dag = {}
        for component in components:
            # Check if all plugin dependencies for a component are available and of
            # compatible versions. If not, skip loading that plugin entirely. But
            # continue to try loading other plugins
            try:
                self.validate_component_component_dependencies(
                    component=component,
                    registered_components=already_loaded_components + components,
                )
                valid_component_labels_dag[component.label] = set()
                for dependency in component.component_dependencies:
                    # Skip adding a dependency to the DAG if it is already loaded.
                    if dependency.name in already_loaded_label_component_map:
                        continue
                    valid_component_labels_dag[component.label].add(dependency.name)
            except ComponentDependencyError as exc:
                skipped_components.append((component, exc))

        def in_skipped_components(
            label: str,
        ) -> bool:
            for component, _ in skipped_components:
                if component.label == label:
                    return True
            return False

        # Construct DAG from only the valid components to resolve component start
        # order. The nodes of the DAG are the labels of the plugins being loaded.
        while True:
            clean_pass = True
            for (
                component_label,
                dependency_labels,
            ) in valid_component_labels_dag.copy().items():
                for dep_label in dependency_labels:
                    if in_skipped_components(dep_label):
                        skipped_component = current_batch_label_component_map[
                            component_label
                        ]
                        skipped_components.append(
                            (
                                skipped_component,
                                self._component_exceptions.depends_on_invalid_component_dependency(
                                    component_str=str(skipped_component),
                                    invalid_dependency=dep_label,
                                ),
                            ),
                        )
                        del valid_component_labels_dag[component_label]
                        clean_pass = False
                        break
            if clean_pass:
                break

        # Check for cyclic dependencies in the dependency graph before proceeding to
        # load plugins. Cyclic dependencies abort the entire load process by raising
        # `graphlib.CycleError` which should be handled upwards.
        topological_sorter = graphlib.TopologicalSorter(valid_component_labels_dag)
        ordered_load_components = [
            current_batch_label_component_map[label]
            for label in topological_sorter.static_order()
        ]  # Construct order of plugins to load
        return ordered_load_components, skipped_components
