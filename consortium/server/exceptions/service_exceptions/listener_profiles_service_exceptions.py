"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`ListenerProfilesServiceError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfilesServiceError]
        - [`ListenerProfileNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileNotFoundError]
        - [`ListenerProfileLoadingError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileLoadingError]
            - [`InvalidListenerProfileManifestFileError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfileManifestFileError]
                - [`InvalidListenerProfileManifestFileJSONError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfileManifestFileJSONError]
                - [`InvalidListenerProfileManifestFileSchemaError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfileManifestFileSchemaError]
            - [`InvalidListenerProfilePyProjectFileError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfilePyProjectFileError]
            - [`InvalidListenerProfilePyProjectFileTOMLError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfilePyProjectFileTOMLError]
            - [`InvalidListenerProfilePyProjectFileDependencyError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfilePyProjectFileDependencyError]
            - [`InvalidListenerProfileDirectoryStructureError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfileDirectoryStructureError]
                - [`ListenerProfileManifestFileNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileManifestFileNotFoundError]
                - [`ListenerProfileEntryPointModuleNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileEntryPointModuleNotFoundError]
            - [`InvalidListenerProfileImplementationError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InvalidListenerProfileImplementationError]
                - [`ListenerProfileSymbolNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileSymbolNotFoundError]
                - [`ListenerProfileInterfaceError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileInterfaceError]
                - [`InternalListenerProfileError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.InternalListenerProfileError]
            - [`IncompatibleListenerProfileFrameworkVersionError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.IncompatibleListenerProfileFrameworkVersionError]
            - [`ListenerProfileAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileAlreadyRegisteredError]
            - [`DuplicateListenerProfileLabelError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.DuplicateListenerProfileLabelError]
        - [`ListenerProfileDependencyError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileDependencyError]
            - [`ThirdPartyDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ThirdPartyDependencyNotFoundError]
            - [`IncompatibleThirdPartyDependencyVersionError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.IncompatibleThirdPartyDependencyVersionError]
            - [`ExtensionDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ExtensionDependencyNotFoundError]
            - [`IncompatibleExtensionDependencyVersionError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.IncompatibleExtensionDependencyVersionError]
            - [`ListenerProfileDependsOnInvalidExtensionDependencyError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileDependsOnInvalidExtensionDependencyError]
            - [`ListenerProfileDependencyCycleError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileDependencyCycleError]
            - [`ConflictingListenerProfileLabelError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ConflictingListenerProfileLabelError]
            - [`ExtensionDependencyNotRunningError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ExtensionDependencyNotRunningError]
        - [`ListenerProfileDiscoveryFileSystemError`][consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions.ListenerProfileDiscoveryFileSystemError]

The loading, dependency, and registry exceptions below carry no `__init__` of their own: they
are constructed by the shared extension loader/registry pipeline with the generic extension
keyword arguments (`extension_directory`, `extension_str`, `extension_id`, ...) inherited from
their `extensions_service_exceptions` base. `ListenerProfileDiscoveryFileSystemError` also
carries no `__init__` of its own: it inherits the `operation`/`path`/`underlying_error`
constructor from `ExtensionDiscoveryFileSystemError` so it plugs directly into the shared
`wrap_filesystem_errors` helper.
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class ListenerProfilesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the listener profiles service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "LISTENER_PROFILES_SERVICE_ERROR"


class ListenerProfileNotFoundError(
    ListenerProfilesServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested listener profile with the provided listener profile ID was not
    found in the listener profiles service.
    """

    code = "LISTENER_PROFILE_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "listener profile"


class ListenerProfileLoadingError(
    ListenerProfilesServiceError,
    ext_excs.ExtensionLoadingError,
):
    """Base exception for all errors that occur during the loading of a listener profile."""

    code = "LISTENER_PROFILE_LOADING_ERROR"

    _EXTENSION_TYPE = "listener profile"


class InvalidListenerProfileManifestFileError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionManifestFileError,
):
    """Base exception for all errors that occur due to an invalid listener profile
    manifest file during listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_MANIFEST_FILE_ERROR"


class InvalidListenerProfileManifestFileJSONError(
    InvalidListenerProfileManifestFileError,
    ext_excs.InvalidExtensionManifestFileJSONError,
):
    """Raised when the listener profile manifest file is not valid JSON during
    listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_MANIFEST_FILE_JSON_ERROR"


class InvalidListenerProfileManifestFileSchemaError(
    InvalidListenerProfileManifestFileError,
    ext_excs.InvalidExtensionManifestFileSchemaError,
):
    """Raised when the listener profile manifest file does not conform to the expected
    JSON schema during listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_MANIFEST_FILE_SCHEMA_ERROR"


class InvalidListenerProfilePyProjectFileError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileError,
):
    """Base exception for all errors that occur due to an invalid `pyproject.toml` file
    during listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_PYPROJECT_FILE_ERROR"


class InvalidListenerProfilePyProjectFileTOMLError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileTOMLError,
):
    """Raised when the `pyproject.toml` file is not a valid TOML file during listener profile
    loading.
    """

    code = "INVALID_LISTENER_PROFILE_PYPROJECT_FILE_TOML_ERROR"


class InvalidListenerProfilePyProjectFileDependencyError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileDependencyError,
):
    """Raised when the `pyproject.toml` file contains an invalid dependency entry during
    listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_PYPROJECT_FILE_DEPENDENCY_ERROR"


class InvalidListenerProfileDirectoryStructureError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionDirectoryStructureError,
):
    """Base exception for all errors that occur due to an invalid listener profile
    directory structure during listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_DIRECTORY_STRUCTURE_ERROR"


class ListenerProfileManifestFileNotFoundError(
    InvalidListenerProfileDirectoryStructureError,
    ext_excs.ExtensionManifestFileNotFoundError,
):
    """Raised when the listener profile manifest file is not found in the listener
    profile directory during listener profile loading.
    """

    code = "LISTENER_PROFILE_MANIFEST_FILE_NOT_FOUND_ERROR"


class ListenerProfileEntryPointModuleNotFoundError(
    InvalidListenerProfileDirectoryStructureError,
    ext_excs.ExtensionEntryPointModuleNotFoundError,
):
    """Raised when the listener profile entry point module specified in the manifest
    file is not found in the listener profile directory during listener profile loading.
    """

    code = "LISTENER_PROFILE_ENTRY_POINT_MODULE_NOT_FOUND_ERROR"


class InvalidListenerProfileImplementationError(
    ListenerProfileLoadingError,
    ext_excs.InvalidExtensionImplementationError,
):
    """Base exception for all errors that occur due to the listener profile not
    implementing the required interface during listener profile loading.
    """

    code = "INVALID_LISTENER_PROFILE_IMPLEMENTATION_ERROR"


class ListenerProfileSymbolNotFoundError(
    InvalidListenerProfileImplementationError,
    ext_excs.ExtensionSymbolNotFoundError,
):
    """Raised when the listener profile symbol name specified in the manifest file is
    not found in the listener profile entry point module during listener profile loading.
    """

    code = "LISTENER_PROFILE_SYMBOL_NOT_FOUND_ERROR"


class ListenerProfileInterfaceError(
    InvalidListenerProfileImplementationError,
    ext_excs.ExtensionInterfaceError,
):
    """Raised when the listener profile class does not implement the required interface during
    listener profile loading.
    """

    code = "LISTENER_PROFILE_INTERFACE_ERROR"


class InternalListenerProfileError(
    InvalidListenerProfileImplementationError,
    ext_excs.InternalExtensionError,
):
    """Raised when an unhandled exception from within the listener profile is raised during
    listener profile loading.
    """

    code = "INTERNAL_LISTENER_PROFILE_ERROR"


class IncompatibleListenerProfileFrameworkVersionError(
    ListenerProfileLoadingError,
    ext_excs.IncompatibleExtensionFrameworkVersionError,
):
    """Raised when a listener profile's required framework version is incompatible with the
    current framework version during listener profile loading.
    """

    code = "INCOMPATIBLE_LISTENER_PROFILE_FRAMEWORK_VERSION_ERROR"


class ListenerProfileAlreadyRegisteredError(
    ListenerProfileLoadingError,
    ext_excs.ExtensionAlreadyRegisteredError,
):
    """Raised when a listener profile with the same ID is already registered in the listener
    profiles service during listener profile loading.
    """

    code = "LISTENER_PROFILE_ALREADY_REGISTERED_ERROR"


class DuplicateListenerProfileLabelError(
    ListenerProfileLoadingError,
    ext_excs.DuplicateExtensionLabelError,
):
    """Raised when the label provided in the listener profile's definition is already in use by
    another listener profile during listener profile loading.
    """

    code = "DUPLICATE_LISTENER_PROFILE_LABEL_ERROR"


class ListenerProfileDependencyError(
    ListenerProfilesServiceError,
    ext_excs.ExtensionDependencyError,
):
    """Base exception for all errors that occur during the resolution of listener profile's
    dependencies.
    """

    code = "LISTENER_PROFILE_DEPENDENCY_ERROR"

    _EXTENSION_TYPE = "listener profile"


class ThirdPartyDependencyNotFoundError(
    ListenerProfileDependencyError,
    ext_excs.ThirdPartyDependencyNotFoundError,
):
    """Raised when a third-party dependency required by a listener profile is not installed
    during listener profile dependency resolution.
    """

    code = "THIRD_PARTY_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleThirdPartyDependencyVersionError(
    ListenerProfileDependencyError,
    ext_excs.IncompatibleThirdPartyDependencyVersionError,
):
    """Raised when a third-party dependency's installed version is incompatible with the
    version required by the listener profile during listener profile dependency resolution.
    """

    code = "INCOMPATIBLE_THIRD_PARTY_DEPENDENCY_VERSION_ERROR"


class ExtensionDependencyNotFoundError(
    ListenerProfileDependencyError,
    ext_excs.ExtensionDependencyNotFoundError,
):
    """Raised when an extension dependency required by the listener profile is not found in the
    extensions service during listener profile dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleExtensionDependencyVersionError(
    ListenerProfileDependencyError,
    ext_excs.IncompatibleExtensionDependencyVersionError,
):
    """Raised when an extension dependency's version is incompatible with the version required
    by the listener profile during listener profile dependency resolution.
    """

    code = "INCOMPATIBLE_EXTENSION_DEPENDENCY_VERSION_ERROR"


class ListenerProfileDependsOnInvalidExtensionDependencyError(
    ListenerProfileDependencyError,
    ext_excs.ExtensionDependsOnInvalidExtensionDependencyError,
):
    """Raised when a listener profile depends on another extension dependency that itself has
    invalid dependencies during listener profile dependency resolution.
    """

    code = "LISTENER_PROFILE_DEPENDS_ON_INVALID_EXTENSION_DEPENDENCY_ERROR"


class ListenerProfileDependencyCycleError(
    ListenerProfileDependencyError,
    ext_excs.ExtensionDependencyCycleError,
):
    """Raised when a listener profile is part of a dependency cycle during listener profile
    dependency resolution.
    """

    code = "LISTENER_PROFILE_DEPENDENCY_CYCLE_ERROR"


class ConflictingListenerProfileLabelError(
    ListenerProfileDependencyError,
    ext_excs.ConflictingExtensionLabelError,
):
    """Raised during listener profile dependency resolution when a listener profile's label is also
    used by another listener profile in the same load or by one that is already loaded.
    """

    code = "CONFLICTING_LISTENER_PROFILE_LABEL_ERROR"


class ExtensionDependencyNotRunningError(
    ListenerProfileDependencyError,
    ext_excs.ExtensionDependencyNotRunningError,
):
    """Raised when an extension dependency required by the listener profile is present but not
    currently running during listener profile dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_RUNNING_ERROR"


class ListenerProfileDiscoveryFileSystemError(
    ListenerProfilesServiceError,
    ext_excs.ExtensionDiscoveryFileSystemError,
):
    """Raised when a recursive filesystem scan for listener profiles fails at the filesystem level."""

    code = "LISTENER_PROFILE_DISCOVERY_FILE_SYSTEM_ERROR"
