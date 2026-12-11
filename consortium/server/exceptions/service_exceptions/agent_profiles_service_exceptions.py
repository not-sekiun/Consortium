"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AgentProfilesServiceError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfilesServiceError]
        - [`AgentProfileNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileNotFoundError]
        - [`AgentProfileLoadingError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileLoadingError]
            - [`InvalidAgentProfileManifestFileError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfileManifestFileError]
                - [`InvalidAgentProfileManifestFileJSONError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfileManifestFileJSONError]
                - [`InvalidAgentProfileManifestFileSchemaError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfileManifestFileSchemaError]
            - [`InvalidAgentProfilePyProjectFileError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfilePyProjectFileError]
            - [`InvalidAgentProfilePyProjectFileTOMLError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfilePyProjectFileTOMLError]
            - [`InvalidAgentProfilePyProjectFileDependencyError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfilePyProjectFileDependencyError]
            - [`InvalidAgentProfileDirectoryStructureError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfileDirectoryStructureError]
                - [`AgentProfileManifestFileNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileManifestFileNotFoundError]
                - [`AgentProfileEntryPointModuleNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileEntryPointModuleNotFoundError]
            - [`InvalidAgentProfileImplementationError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InvalidAgentProfileImplementationError]
                - [`AgentProfileSymbolNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileSymbolNotFoundError]
                - [`AgentProfileInterfaceError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileInterfaceError]
                - [`InternalAgentProfileError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.InternalAgentProfileError]
            - [`IncompatibleAgentProfileFrameworkVersionError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.IncompatibleAgentProfileFrameworkVersionError]
            - [`AgentProfileAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileAlreadyRegisteredError]
            - [`DuplicateAgentProfileLabelError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.DuplicateAgentProfileLabelError]
        - [`AgentProfileDependencyError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileDependencyError]
            - [`ThirdPartyDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.ThirdPartyDependencyNotFoundError]
            - [`IncompatibleThirdPartyDependencyVersionError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.IncompatibleThirdPartyDependencyVersionError]
            - [`ExtensionDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.ExtensionDependencyNotFoundError]
            - [`IncompatibleExtensionDependencyVersionError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.IncompatibleExtensionDependencyVersionError]
            - [`AgentProfileDependsOnInvalidExtensionDependencyError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileDependsOnInvalidExtensionDependencyError]
            - [`AgentProfileDependencyCycleError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileDependencyCycleError]
            - [`ConflictingAgentProfileLabelError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.ConflictingAgentProfileLabelError]
            - [`ExtensionDependencyNotRunningError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.ExtensionDependencyNotRunningError]
        - [`AgentProfileDiscoveryFileSystemError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileDiscoveryFileSystemError]

The loading, dependency, and registry exceptions below carry no `__init__` of their own: they
are constructed by the shared extension loader/registry pipeline with the generic extension
keyword arguments (`extension_directory`, `extension_str`, `extension_id`, ...) inherited from
their `extensions_service_exceptions` base. `AgentProfileDiscoveryFileSystemError` also carries
no `__init__` of its own: it inherits the `operation`/`path`/`underlying_error` constructor from
`ExtensionDiscoveryFileSystemError` so it plugs directly into the shared
`wrap_filesystem_errors` helper.
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AgentProfilesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the agent profiles service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "AGENT_PROFILES_SERVICE_ERROR"


class AgentProfileNotFoundError(
    AgentProfilesServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested agent profile with the provided agent profile ID was not
    found in the agent profiles service.
    """

    code = "AGENT_PROFILE_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "agent profile"


class AgentProfileLoadingError(
    AgentProfilesServiceError,
    ext_excs.ExtensionLoadingError,
):
    """Base exception for all errors that occur during the loading of an agent profile."""

    code = "AGENT_PROFILE_LOADING_ERROR"

    _EXTENSION_TYPE = "agent profile"


class InvalidAgentProfileManifestFileError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionManifestFileError,
):
    """Base exception for all errors that occur due to an invalid agent profile
    manifest file during agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_MANIFEST_FILE_ERROR"


class InvalidAgentProfileManifestFileJSONError(
    InvalidAgentProfileManifestFileError,
    ext_excs.InvalidExtensionManifestFileJSONError,
):
    """Raised when the agent profile manifest file is not valid JSON during agent
    profile loading.
    """

    code = "INVALID_AGENT_PROFILE_MANIFEST_FILE_JSON_ERROR"


class InvalidAgentProfileManifestFileSchemaError(
    InvalidAgentProfileManifestFileError,
    ext_excs.InvalidExtensionManifestFileSchemaError,
):
    """Raised when the agent profile manifest file does not conform to the expected
    JSON schema during agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_MANIFEST_FILE_SCHEMA_ERROR"


class InvalidAgentProfilePyProjectFileError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileError,
):
    """Base exception for all errors that occur due to an invalid `pyproject.toml` file
    during agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_PYPROJECT_FILE_ERROR"


class InvalidAgentProfilePyProjectFileTOMLError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileTOMLError,
):
    """Raised when the `pyproject.toml` file is not a valid TOML file during agent profile
    loading.
    """

    code = "INVALID_AGENT_PROFILE_PYPROJECT_FILE_TOML_ERROR"


class InvalidAgentProfilePyProjectFileDependencyError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionPyProjectFileDependencyError,
):
    """Raised when the `pyproject.toml` file contains an invalid dependency entry during
    agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_PYPROJECT_FILE_DEPENDENCY_ERROR"


class InvalidAgentProfileDirectoryStructureError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionDirectoryStructureError,
):
    """Base exception for all errors that occur due to an invalid agent profile
    directory structure during agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_DIRECTORY_STRUCTURE_ERROR"


class AgentProfileManifestFileNotFoundError(
    InvalidAgentProfileDirectoryStructureError,
    ext_excs.ExtensionManifestFileNotFoundError,
):
    """Raised when the agent profile manifest file is not found in the agent profile
    directory during agent profile loading.
    """

    code = "AGENT_PROFILE_MANIFEST_FILE_NOT_FOUND_ERROR"


class AgentProfileEntryPointModuleNotFoundError(
    InvalidAgentProfileDirectoryStructureError,
    ext_excs.ExtensionEntryPointModuleNotFoundError,
):
    """Raised when the agent profile entry point module specified in the manifest file
    is not found in the agent profile directory during agent profile loading.
    """

    code = "AGENT_PROFILE_ENTRY_POINT_MODULE_NOT_FOUND_ERROR"


class InvalidAgentProfileImplementationError(
    AgentProfileLoadingError,
    ext_excs.InvalidExtensionImplementationError,
):
    """Base exception for all errors that occur due to the agent profile not
    implementing the required interface during agent profile loading.
    """

    code = "INVALID_AGENT_PROFILE_IMPLEMENTATION_ERROR"


class AgentProfileSymbolNotFoundError(
    InvalidAgentProfileImplementationError,
    ext_excs.ExtensionSymbolNotFoundError,
):
    """Raised when the agent profile symbol name specified in the manifest file is not
    found in the agent profile entry point module during agent profile loading.
    """

    code = "AGENT_PROFILE_SYMBOL_NOT_FOUND_ERROR"


class AgentProfileInterfaceError(
    InvalidAgentProfileImplementationError,
    ext_excs.ExtensionInterfaceError,
):
    """Raised when the agent profile class does not implement the required interface during
    agent profile loading.
    """

    code = "AGENT_PROFILE_INTERFACE_ERROR"


class InternalAgentProfileError(
    InvalidAgentProfileImplementationError,
    ext_excs.InternalExtensionError,
):
    """Raised when an unhandled exception from within the agent profile is raised during
    agent profile loading.
    """

    code = "INTERNAL_AGENT_PROFILE_ERROR"


class IncompatibleAgentProfileFrameworkVersionError(
    AgentProfileLoadingError,
    ext_excs.IncompatibleExtensionFrameworkVersionError,
):
    """Raised when an agent profile's required framework version is incompatible with the
    current framework version during agent profile loading.
    """

    code = "INCOMPATIBLE_AGENT_PROFILE_FRAMEWORK_VERSION_ERROR"


class AgentProfileAlreadyRegisteredError(
    AgentProfileLoadingError,
    ext_excs.ExtensionAlreadyRegisteredError,
):
    """Raised when an agent profile with the same ID is already registered in the agent
    profiles service during agent profile loading.
    """

    code = "AGENT_PROFILE_ALREADY_REGISTERED_ERROR"


class DuplicateAgentProfileLabelError(
    AgentProfileLoadingError,
    ext_excs.DuplicateExtensionLabelError,
):
    """Raised when the label provided in the agent profile's definition is already in use by
    another agent profile during agent profile loading.
    """

    code = "DUPLICATE_AGENT_PROFILE_LABEL_ERROR"


class AgentProfileDependencyError(
    AgentProfilesServiceError,
    ext_excs.ExtensionDependencyError,
):
    """Base exception for all errors that occur during the resolution of agent profile
    dependencies.
    """

    code = "AGENT_PROFILE_DEPENDENCY_ERROR"

    _EXTENSION_TYPE = "agent profile"


class ThirdPartyDependencyNotFoundError(
    AgentProfileDependencyError,
    ext_excs.ThirdPartyDependencyNotFoundError,
):
    """Raised when a third-party dependency required by an agent profile is not installed
    during agent profile dependency resolution.
    """

    code = "THIRD_PARTY_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleThirdPartyDependencyVersionError(
    AgentProfileDependencyError,
    ext_excs.IncompatibleThirdPartyDependencyVersionError,
):
    """Raised when a third-party dependency's installed version is incompatible with the
    version required by the agent profile during agent profile dependency resolution.
    """

    code = "INCOMPATIBLE_THIRD_PARTY_DEPENDENCY_VERSION_ERROR"


class ExtensionDependencyNotFoundError(
    AgentProfileDependencyError,
    ext_excs.ExtensionDependencyNotFoundError,
):
    """Raised when an extension dependency required by the agent profile is not found in the
    extensions service during agent profile dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleExtensionDependencyVersionError(
    AgentProfileDependencyError,
    ext_excs.IncompatibleExtensionDependencyVersionError,
):
    """Raised when an extension dependency's version is incompatible with the version required
    by the agent profile during agent profile dependency resolution.
    """

    code = "INCOMPATIBLE_EXTENSION_DEPENDENCY_VERSION_ERROR"


class AgentProfileDependsOnInvalidExtensionDependencyError(
    AgentProfileDependencyError,
    ext_excs.ExtensionDependsOnInvalidExtensionDependencyError,
):
    """Raised when an agent profile depends on another extension dependency that itself has
    invalid dependencies during agent profile dependency resolution.
    """

    code = "AGENT_PROFILE_DEPENDS_ON_INVALID_EXTENSION_DEPENDENCY_ERROR"


class AgentProfileDependencyCycleError(
    AgentProfileDependencyError,
    ext_excs.ExtensionDependencyCycleError,
):
    """Raised when an agent profile is part of a dependency cycle during agent profile
    dependency resolution.
    """

    code = "AGENT_PROFILE_DEPENDENCY_CYCLE_ERROR"


class ConflictingAgentProfileLabelError(
    AgentProfileDependencyError,
    ext_excs.ConflictingExtensionLabelError,
):
    """Raised during agent profile dependency resolution when an agent profile's label is also
    used by another agent profile in the same load or by one that is already loaded.
    """

    code = "CONFLICTING_AGENT_PROFILE_LABEL_ERROR"


class ExtensionDependencyNotRunningError(
    AgentProfileDependencyError,
    ext_excs.ExtensionDependencyNotRunningError,
):
    """Raised when an extension dependency required by the agent profile is present but not
    currently running during agent profile dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_RUNNING_ERROR"


class AgentProfileDiscoveryFileSystemError(
    AgentProfilesServiceError,
    ext_excs.ExtensionDiscoveryFileSystemError,
):
    """Raised when a recursive filesystem scan for agent profiles fails at the filesystem level."""

    code = "AGENT_PROFILE_DISCOVERY_FILE_SYSTEM_ERROR"
