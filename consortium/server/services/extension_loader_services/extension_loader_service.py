import graphlib
import importlib.metadata
import json
import pathlib
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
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
    DuplicateExtensionLabelError,
    ExtensionAlreadyRegisteredError,
    ExtensionDependencyError,
    ExtensionDependencyNotFoundError,
    ExtensionDependsOnInvalidExtensionDependencyError,
    ExtensionEntryPointModuleNotFoundError,
    ExtensionInterfaceError,
    ExtensionLoadingError,
    ExtensionManifestFileNotFoundError,
    ExtensionNotFoundError,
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
from consortium.server.extension_discovery import (
    MANIFEST_FILE_NAME,
    find_extension_manifests,
    find_hidden_extension_manifests,
)
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
    ExtensionType,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils import format_validation_error

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


# A per-domain set of exception classes raised across the extension loading and registry
# pipeline. The shared loader and registry raise from this set (via self._exceptions.<slot>)
# so a domain (plugins, event hooks, listener profiles, agent profiles) can surface its own
# exception types directly, without a downstream remapping layer converting generic
# extension errors into domain errors.
#
# Every slot defaults to the generic extension exception, so a domain that does not override
# a slot transparently raises the generic type and behaves exactly as it would have before an
# exception set was introduced. A domain opts in by constructing an ExtensionExceptions with
# the slots it wants replaced by its own subclasses.
@dataclass(frozen=True)
class ExtensionLoadingExceptions:
    manifest_file_not_found: type[ExtensionManifestFileNotFoundError] = (
        ExtensionManifestFileNotFoundError
    )
    invalid_manifest_file_json: type[InvalidExtensionManifestFileJSONError] = (
        InvalidExtensionManifestFileJSONError
    )
    invalid_manifest_file_schema: type[InvalidExtensionManifestFileSchemaError] = (
        InvalidExtensionManifestFileSchemaError
    )
    invalid_pyproject_file_toml: type[InvalidExtensionPyProjectFileTOMLError] = (
        InvalidExtensionPyProjectFileTOMLError
    )
    invalid_pyproject_file_dependency: type[
        InvalidExtensionPyProjectFileDependencyError
    ] = InvalidExtensionPyProjectFileDependencyError
    third_party_dependency_not_found: type[ThirdPartyDependencyNotFoundError] = (
        ThirdPartyDependencyNotFoundError
    )
    incompatible_third_party_dependency_version: type[
        IncompatibleThirdPartyDependencyVersionError
    ] = IncompatibleThirdPartyDependencyVersionError
    entry_point_module_not_found: type[ExtensionEntryPointModuleNotFoundError] = (
        ExtensionEntryPointModuleNotFoundError
    )
    symbol_not_found: type[ExtensionSymbolNotFoundError] = ExtensionSymbolNotFoundError
    interface_error: type[ExtensionInterfaceError] = ExtensionInterfaceError
    internal_error: type[InternalExtensionError] = InternalExtensionError
    incompatible_framework_version: type[IncompatibleExtensionFrameworkVersionError] = (
        IncompatibleExtensionFrameworkVersionError
    )
    extension_dependency_not_found: type[ExtensionDependencyNotFoundError] = (
        ExtensionDependencyNotFoundError
    )
    incompatible_extension_dependency_version: type[
        IncompatibleExtensionDependencyVersionError
    ] = IncompatibleExtensionDependencyVersionError
    depends_on_invalid_extension_dependency: type[
        ExtensionDependsOnInvalidExtensionDependencyError
    ] = ExtensionDependsOnInvalidExtensionDependencyError
    not_found: type[ExtensionNotFoundError] = ExtensionNotFoundError
    already_registered: type[ExtensionAlreadyRegisteredError] = (
        ExtensionAlreadyRegisteredError
    )
    duplicate_label: type[DuplicateExtensionLabelError] = DuplicateExtensionLabelError


# Default base service that loads extensions from directories. Expects to
# load a single extension from each directory.
class ExtensionLoaderService[Extension: ExtensionMetadata]:
    _extension_type: type[Extension]
    # Domain-specific framework error(s) that can surface during import or
    # instantiation of an extension. These are distinct from Extension*Error, which
    # describes failures in the loader infrastructure itself (missing manifest,
    # bad entry point, etc.). Domain errors originate in the implementation being
    # loaded and carry their own precise semantics, so they must be re-raised
    # directly rather than wrapped as InternalExtensionError.
    _extension_framework_error: type[Exception] | tuple[type[Exception], ...]
    _extension_manifest_type: ExtensionType
    # The set of exception classes this loader (and its registry) raise. Defaults to the
    # generic extension exceptions; a domain loader overrides slots with its own subclasses
    # so domain errors are raised directly instead of being remapped downstream.
    _extension_exceptions: ExtensionLoadingExceptions = ExtensionLoadingExceptions()

    def __init__(
        self,
        release_service: ReleaseService,
        paths_service: PathsService,
        get_extension_services: Callable[[], ExtensionServices],
    ) -> None:
        self._consortium_root = paths_service.consortium_root
        self._release = release_service.release
        self._get_extension_services = get_extension_services
        self._logger = logger.bind(
            logger_name=type(self).__name__,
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
        try:
            with manifest_file_path.open("r", encoding="utf-8") as manifest_file:
                manifest_json = json.load(manifest_file)
            manifest = ExtensionManifestModel.model_validate(manifest_json)
        except FileNotFoundError:
            raise self._extension_exceptions.manifest_file_not_found(
                extension_directory=str(extension_directory),
            ) from None
        except json.JSONDecodeError:
            raise self._extension_exceptions.invalid_manifest_file_json(
                extension_directory=str(extension_directory),
            ) from None
        except ValidationError as exc:
            raise self._extension_exceptions.invalid_manifest_file_schema(
                extension_directory=str(extension_directory),
                json_schema_error_message=format_validation_error(exc),
            ) from None

        if manifest.type is not None and manifest.type != self._extension_manifest_type:
            raise self._extension_exceptions.invalid_manifest_file_schema(
                extension_directory=str(extension_directory),
                json_schema_error_message=(
                    f"Extension type '{manifest.type}' does not match expected "
                    f"type '{self._extension_manifest_type}'"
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
                raise self._extension_exceptions.invalid_pyproject_file_toml(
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
                    raise self._extension_exceptions.incompatible_third_party_dependency_version(
                        extension_directory=str(extension_directory),
                        third_party_dependency_name=dependency.name,
                        required_version=str(dependency.specifier),
                        installed_version=dependency_version,
                    )
                dependencies.add(dependency)
            except importlib.metadata.PackageNotFoundError:
                raise self._extension_exceptions.third_party_dependency_not_found(
                    extension_directory=str(extension_directory),
                    third_party_dependency_name=dependency.name,
                ) from None
            except requirements.InvalidRequirement:
                raise self._extension_exceptions.invalid_pyproject_file_dependency(
                    extension_directory=str(extension_directory),
                    invalid_dependency_entry=entry,
                ) from None
        return dependencies

    @staticmethod
    def _attach_third_party_dependencies_to_extension_class(
        extension_class: type[Extension],
        dependencies: set[requirements.Requirement],
    ) -> type[Extension]:
        extension_class.third_party_dependencies = dependencies
        return extension_class

    def _validate_extension_directory_structure(
        self,
        extension_directory: pathlib.Path,
        extension_module: str,
        extension_symbol: str,
    ) -> type[Extension]:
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
            raise self._extension_exceptions.entry_point_module_not_found(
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
        except ValueError:
            raise self._extension_exceptions.entry_point_module_not_found(
                entry_point_module=str(extension_file),
                extension_directory=str(extension_directory),
            ) from None

        # Check for exceptions that occur during import
        try:
            # Check to see if the module was already imported, if so reload it to get
            # latest changes.
            if extension_module_path in sys.modules:
                extension_module = importlib.reload(
                    sys.modules[extension_module_path],
                )
            else:
                extension_module = importlib.import_module(extension_module_path)
        # Domain framework errors (e.g. a build step overriding a final method) are
        # raised via __init_subclass__ at class definition time, which fires during
        # import. Re-raise them directly so callers receive the precise domain error.
        except self._extension_framework_error as exc:
            raise exc from None
        # This should only catch errors that are not related to the extension project.
        except Exception as exc:
            raise self._extension_exceptions.internal_error(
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
            raise self._extension_exceptions.symbol_not_found(
                entry_point_symbol=extension_symbol,
                extension_directory=str(extension_directory),
                entry_point_module=str(extension_file),
            ) from None

    @staticmethod
    def _get_extension_framework_version_compatibility(
        extension_class: type[Extension],
    ) -> version.Version:
        return extension_class.compatible_framework_version

    def _validate_extension_framework_version_compatibility(
        self,
        extension_class: type[Extension],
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
            raise self._extension_exceptions.incompatible_framework_version(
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
    ) -> Extension:
        # Check for correct inheritance and instantiation of classes.
        if not issubclass(extension_class, self._extension_type):
            raise self._extension_exceptions.interface_error(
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
        except self._extension_framework_error as exc:
            raise exc from None
        except Exception as exc:
            raise self._extension_exceptions.internal_error(
                extension_directory=str(extension_directory),
                internal_error_message=str(exc),
            ) from None
        finally:
            extension_class._services = previous_services
        extension_object._services = extension_services
        return extension_object

    @staticmethod
    def _assemble_extension(
        extension_object: Extension,
    ) -> Extension:
        # Hook to assemble the loaded object once validation is done: profile loaders
        # link and wrap it. This does not validate.
        return extension_object

    def get_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> Extension | None:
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
        return self._assemble_extension(
            extension_object=extension_object,
        )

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
        list[Extension],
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
            except self._extension_framework_error as exc:
                errored_extensions.append((directory, exc))
            # Any other unexpected error is contained to its own extension so one bad
            # extension cannot abort loading the rest.
            except Exception as exc:
                errored_extensions.append(
                    (
                        directory,
                        self._extension_exceptions.internal_error(
                            extension_directory=str(directory),
                            internal_error_message=str(exc),
                        ),
                    )
                )
        return retrieved_extensions, skipped_extensions, errored_extensions

    def validate_extension_extension_dependencies(
        self,
        extension: Extension,
        registered_extensions: list[Extension],
    ) -> bool:
        label_registered_extension_map = {
            registered_extension.label: registered_extension
            for registered_extension in registered_extensions
        }
        for dependency in extension.extension_dependencies:
            # Check dependency exists
            if dependency.name not in label_registered_extension_map:
                raise self._extension_exceptions.extension_dependency_not_found(
                    extension_str=str(extension),
                    missing_dependency=dependency.name,
                ) from None
            if (
                label_registered_extension_map[dependency.name].version
                and label_registered_extension_map[dependency.name].version
                not in dependency.specifier
            ):
                raise self._extension_exceptions.incompatible_extension_dependency_version(
                    extension_str=str(extension),
                    incompatible_dependency=dependency.name,
                    required_version=str(dependency.specifier),
                    installed_version=str(
                        label_registered_extension_map[dependency.name].version,
                    ),
                ) from None
        return True

    def resolve_extension_load_order(
        # TODO: abstract load order across plugins listeners event hooks and generators.
        #  ie an event hook depends on a listener and a plugin to be installed. Keep as
        #  `Any` for now
        self,
        extensions: list[Extension],
        already_loaded_extensions: list[Any],
    ) -> tuple[
        list[Extension],
        list[tuple[Extension, ExtensionDependencyError]],
    ]:
        already_loaded_label_extension_map = {
            extension.label: extension for extension in already_loaded_extensions
        }
        current_batch_label_extension_map = {
            extension.label: extension for extension in extensions
        }

        # Extract all invalid extensions that cannot be loaded due to missing or
        # incompatible dependencies first. Run first past to construct DAG from only
        # the valid extensions.
        skipped_extensions = []
        valid_extension_labels_dag = {}
        for extension in extensions:
            # Check if all plugin dependencies for an extension are available and of
            # compatible versions. If not, skip loading that plugin entirely. But
            # continue to try loading other plugins
            try:
                self.validate_extension_extension_dependencies(
                    extension=extension,
                    registered_extensions=already_loaded_extensions + extensions,
                )
                valid_extension_labels_dag[extension.label] = set()
                for dependency in extension.extension_dependencies:
                    # Skip adding a dependency to the DAG if it is already loaded.
                    if dependency.name in already_loaded_label_extension_map:
                        continue
                    valid_extension_labels_dag[extension.label].add(dependency.name)
            except ExtensionDependencyError as exc:
                skipped_extensions.append((extension, exc))

        def in_skipped_extensions(
            label: str,
        ) -> bool:
            for extension, _ in skipped_extensions:
                if extension.label == label:
                    return True
            return False

        # Construct DAG from only the valid extensions to resolve extension start
        # order. The nodes of the DAG are the labels of the plugins being loaded.
        while True:
            clean_pass = True
            for (
                extension_label,
                dependency_labels,
            ) in valid_extension_labels_dag.copy().items():
                for dep_label in dependency_labels:
                    if in_skipped_extensions(dep_label):
                        skipped_extension = current_batch_label_extension_map[
                            extension_label
                        ]
                        skipped_extensions.append(
                            (
                                skipped_extension,
                                self._extension_exceptions.depends_on_invalid_extension_dependency(
                                    extension_str=str(skipped_extension),
                                    invalid_dependency=dep_label,
                                ),
                            ),
                        )
                        del valid_extension_labels_dag[extension_label]
                        clean_pass = False
                        break
            if clean_pass:
                break

        # Check for cyclic dependencies in the dependency graph before proceeding to
        # load plugins. Cyclic dependencies abort the entire load process by raising
        # `graphlib.CycleError` which should be handled upwards.
        topological_sorter = graphlib.TopologicalSorter(valid_extension_labels_dag)
        ordered_load_extensions = [
            current_batch_label_extension_map[label]
            for label in topological_sorter.static_order()
        ]  # Construct order of plugins to load
        return ordered_load_extensions, skipped_extensions
