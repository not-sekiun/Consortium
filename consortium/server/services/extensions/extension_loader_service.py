import importlib.metadata
import json
import os
import pathlib
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import packaging.requirements as requirements
import packaging.version as version
from pydantic import ValidationError

from consortium.framework._core.extensions import (
    ExtensionMetadata,
    construct_bound,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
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
    InvalidExtensionPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.models.extension_models import (
    ExtensionManifestModel,
)
from consortium.server.services.extensions.extension_discovery import (
    MANIFEST_FILE_NAME,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)
from consortium.server.services.paths_service import PathsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils.error_utils import format_validation_error

if TYPE_CHECKING:
    from consortium.server.server_services import ExtensionServices


# An extension that was imported and validated but not created yet. It is what load
# ordering and the registry work with until the extension is known to be loading: its
# `__init__` is the author's code and can act on the server, so it must not run for an
# extension that is then skipped.
@dataclass(frozen=True)
class DiscoveredExtension[ExtensionT: ExtensionMetadata]:
    kind: ExtensionKind[ExtensionT]
    extension_class: type[ExtensionT]
    directory: pathlib.Path

    def __str__(self) -> str:
        return f"'{self.label}'"

    @property
    def label(self) -> str:
        return self.extension_class.label

    @property
    def version(self) -> version.Version | None:
        return self.extension_class.version

    # Typed loosely because `ExtensionMetadata` declares `set[str]` but coerces each
    # entry to a `Requirement` when the class is defined.
    @property
    def extension_dependencies(self) -> set[Any]:
        return self.extension_class.extension_dependencies


# Default base service that loads extensions from directories. Expects to
# load a single extension from each directory. What differs per kind of extension
# (manifest type, entry point base class, not-found error) comes from the
# `ExtensionKind` it is built with.
class ExtensionLoaderService[ExtensionT: ExtensionMetadata]:
    @property
    def kind(self) -> ExtensionKind[ExtensionT]:
        return self._kind

    def __init__(
        self,
        kind: ExtensionKind[ExtensionT],
        release_service: ReleaseService,
        paths_service: PathsService,
        get_extension_services: Callable[[str], ExtensionServices],
    ) -> None:
        self._kind = kind
        self._consortium_root = paths_service.consortium_root
        self._release = release_service.release
        self._get_extension_services = get_extension_services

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
        )

        if manifest.type != self._kind.manifest_type:
            raise InvalidExtensionManifestFileSchemaError(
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
                raise InvalidExtensionPyProjectFileTOMLError(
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
                # One for another platform is not installed on this one.
                if dependency.marker is not None and not dependency.marker.evaluate():
                    continue
                # Check dependency exists and is a compatible version without importing
                # the module.
                dependency_version = importlib.metadata.version(dependency.name)
                if dependency_version not in dependency.specifier:
                    raise IncompatibleThirdPartyDependencyVersionError(
                        extension_directory=str(extension_directory),
                        third_party_dependency_name=dependency.name,
                        required_version=str(dependency.specifier),
                        installed_version=dependency_version,
                    )
                dependencies.add(dependency)
            except importlib.metadata.PackageNotFoundError:
                raise ThirdPartyDependencyNotFoundError(
                    extension_directory=str(extension_directory),
                    third_party_dependency_name=dependency.name,
                ) from None
            except requirements.InvalidRequirement:
                raise InvalidExtensionPyProjectFileDependencyError(
                    extension_directory=str(extension_directory),
                    invalid_dependency_entry=entry,
                ) from None
        return dependencies

    @staticmethod
    def _attach_third_party_dependencies_to_extension_class(
        extension_class: type[ExtensionT],
        dependencies: set[requirements.Requirement],
    ) -> type[ExtensionT]:
        extension_class.third_party_dependencies = dependencies
        return extension_class

    def _validate_extension_directory_structure(
        self,
        extension_directory: pathlib.Path,
        extension_module: str,
        extension_symbol: str,
        reimport: bool,
    ) -> type[ExtensionT]:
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
            raise ExtensionEntryPointModuleNotFoundError(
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
            raise ExtensionEntryPointModuleNotFoundError(
                entry_point_module=str(extension_file),
                extension_directory=str(extension_directory),
            ) from None

        if reimport:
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
            raise InternalExtensionError(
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
            raise ExtensionSymbolNotFoundError(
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
        extension_class: type[ExtensionT],
    ) -> version.Version:
        return extension_class.compatible_framework_version

    def _validate_extension_framework_version_compatibility(
        self,
        extension_class: type[ExtensionT],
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
            raise IncompatibleExtensionFrameworkVersionError(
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
    ) -> None:
        # Check for correct inheritance.
        if not issubclass(extension_class, self._kind.entry_point_type):
            raise ExtensionInterfaceError(
                extension_directory=str(extension_directory),
                entry_point_symbol=extension_symbol,
            )

    # Creates a discovered extension, which runs its `__init__`.
    def create_extension(
        self, discovered: DiscoveredExtension[ExtensionT]
    ) -> ExtensionT:
        try:
            return construct_bound(
                cls=discovered.extension_class,
                bind=lambda extension: {
                    "_services": self._get_extension_services(discovered.label)
                },
                arguments={},
            )
        # Same reasoning as import: domain errors raised during instantiation are
        # precise and meaningful, not loader failures, so they must not be wrapped.
        except self._kind.framework_error as exc:
            raise exc from None
        except Exception as exc:
            raise InternalExtensionError(
                extension_directory=str(discovered.directory),
                internal_error_message=str(exc),
            ) from None

    # Imports and validates the extension in a directory without creating it. Returns
    # `None` if it is disabled. `reimport` imports every module of the extension afresh,
    # to pick up changes to any of its files since they were last imported. Without it,
    # modules another extension has already imported are shared with it: importing them
    # again would leave two copies of their classes.
    def discover_extension(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
        reimport: bool = False,
    ) -> DiscoveredExtension[ExtensionT] | None:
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
            reimport=reimport,
        )
        extension_class = self._attach_third_party_dependencies_to_extension_class(
            extension_class=extension_class,
            dependencies=dependencies,
        )
        self._validate_extension_framework_version_compatibility(
            extension_class=extension_class,
        )
        self._validate_extension_class(
            extension_class=extension_class,
            extension_directory=directory,
            extension_symbol=extension_symbol,
        )
        return DiscoveredExtension(
            kind=self._kind,
            extension_class=extension_class,
            directory=directory,
        )


def read_extension_manifest(
    extension_directory: pathlib.Path,
    manifest_file_path: pathlib.Path,
) -> ExtensionManifestModel:
    """Reads and validates an extension's manifest file.

    A function of its own, so a caller that does not know the extension's kind yet can
    read the manifest to find it.

    Args:
        extension_directory: The extension's root directory, for error messages.
        manifest_file_path: The manifest file.

    Returns:
        The validated manifest.

    Raises:
        ExtensionManifestFileNotFoundError: If the manifest file does not exist.
        InvalidExtensionManifestFileJSONError: If it is not valid JSON.
        InvalidExtensionManifestFileSchemaError: If it does not follow the schema.
    """
    try:
        with manifest_file_path.open("r", encoding="utf-8") as manifest_file:
            manifest_json = json.load(manifest_file)
        return ExtensionManifestModel.model_validate(manifest_json)
    except FileNotFoundError:
        raise ExtensionManifestFileNotFoundError(
            extension_directory=str(extension_directory),
        ) from None
    except json.JSONDecodeError:
        raise InvalidExtensionManifestFileJSONError(
            extension_directory=str(extension_directory),
        ) from None
    except ValidationError as exc:
        raise InvalidExtensionManifestFileSchemaError(
            extension_directory=str(extension_directory),
            json_schema_error_message=format_validation_error(exc),
        ) from None
