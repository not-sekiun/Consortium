"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`PluginsServiceError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginsServiceError]
        - [`PluginNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginNotFoundError]
        - [`PluginLoadingError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginLoadingError]
            - [`InvalidPluginManifestFileError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginManifestFileError]
                - [`InvalidPluginManifestFileJSONError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginManifestFileJSONError]
                - [`InvalidPluginManifestFileSchemaError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginManifestFileSchemaError]
            - [`InvalidPluginPyProjectFileError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginPyProjectFileError]
            - [`InvalidPluginPyProjectFileTOMLError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginPyProjectFileTOMLError]
            - [`InvalidPluginPyProjectFileDependencyError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginPyProjectFileDependencyError]
            - [`InvalidPluginDirectoryStructureError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginDirectoryStructureError]
                - [`PluginManifestFileNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginManifestFileNotFoundError]
                - [`PluginEntryPointModuleNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginEntryPointModuleNotFoundError]
            - [`InvalidPluginImplementationError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InvalidPluginImplementationError]
                - [`PluginSymbolNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginSymbolNotFoundError]
                - [`PluginInterfaceError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginInterfaceError]
                - [`InternalPluginError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.InternalPluginError]
            - [`IncompatiblePluginFrameworkVersionError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.IncompatiblePluginFrameworkVersionError]
            - [`PluginAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginAlreadyRegisteredError]
            - [`DuplicatePluginLabelError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.DuplicatePluginLabelError]
            - [`PluginSetupError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginSetupError]
        - [`PluginDependencyError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginDependencyError]
            - [`ThirdPartyDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.ThirdPartyDependencyNotFoundError]
            - [`IncompatibleThirdPartyDependencyVersionError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.IncompatibleThirdPartyDependencyVersionError]
            - [`ExtensionDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.ExtensionDependencyNotFoundError]
            - [`IncompatibleExtensionDependencyVersionError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.IncompatibleExtensionDependencyVersionError]
            - [`PluginDependsOnInvalidExtensionDependencyError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginDependsOnInvalidExtensionDependencyError]
            - [`PluginDependencyCycleError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginDependencyCycleError]
            - [`ConflictingPluginLabelError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.ConflictingPluginLabelError]
            - [`ExtensionDependencyNotRunningError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.ExtensionDependencyNotRunningError]
        - [`PluginUnloadingError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginUnloadingError]
            - [`PluginStopTimeoutError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginStopTimeoutError]
            - [`PluginTeardownError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginTeardownError]
            - [`PluginRequiresServerRestartError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginRequiresServerRestartError]
        - [`PluginDiscoveryFileSystemError`][consortium.server.exceptions.service_exceptions.plugins_service_exceptions.PluginDiscoveryFileSystemError]

The loading, dependency, and registry exceptions below carry no `__init__` of their own: they
are constructed by the shared extension loader/registry pipeline with the generic extension
keyword arguments (`extension_directory`, `extension_str`, `extension_id`, ...) inherited from
their `extensions_service_exceptions` base. Only the unloading errors, which are raised directly
by the plugin registry with a bespoke message, define their own constructor.
`PluginDiscoveryFileSystemError` also carries no `__init__` of its own: it inherits the
`operation`/`path`/`underlying_error` constructor from `ExtensionDiscoveryFileSystemError` so
it plugs directly into the shared `wrap_filesystem_errors` helper.
"""

from pydantic import JsonValue

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class PluginsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the plugins service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "PLUGINS_SERVICE_ERROR"


class PluginNotFoundError(
    PluginsServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested plugin with the provided plugin ID was not found in the
    plugins service.
    """

    code = "PLUGIN_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "plugin"


class PluginLoadingError(PluginsServiceError, ext_excs.ExtensionLoadingError):
    """Base exception for all errors that occur during the loading of a plugin."""

    code = "PLUGIN_LOADING_ERROR"

    _EXTENSION_TYPE = "plugin"


class InvalidPluginManifestFileError(
    PluginLoadingError,
    ext_excs.InvalidExtensionManifestFileError,
):
    """Base exception for all errors that occur due to an invalid plugin manifest
    file during plugin loading.
    """

    code = "INVALID_PLUGIN_MANIFEST_FILE_ERROR"


class InvalidPluginManifestFileJSONError(
    InvalidPluginManifestFileError,
    ext_excs.InvalidExtensionManifestFileJSONError,
):
    """Raised when the plugin manifest file is not valid JSON during plugin
    loading.
    """

    code = "INVALID_PLUGIN_MANIFEST_FILE_JSON_ERROR"


class InvalidPluginManifestFileSchemaError(
    InvalidPluginManifestFileError,
    ext_excs.InvalidExtensionManifestFileSchemaError,
):
    """Raised when the plugin manifest file does not conform to the expected JSON
    schema during plugin loading.
    """

    code = "INVALID_PLUGIN_MANIFEST_FILE_SCHEMA_ERROR"


class InvalidPluginPyProjectFileError(
    PluginLoadingError,
    ext_excs.InvalidExtensionPyProjectFileError,
):
    """Base exception for all errors that occur due to an invalid `pyproject.toml` file
    during plugin loading.
    """

    code = "INVALID_PLUGIN_PYPROJECT_FILE_ERROR"


class InvalidPluginPyProjectFileTOMLError(
    PluginLoadingError,
    ext_excs.InvalidExtensionPyProjectFileTOMLError,
):
    """Raised when the `pyproject.toml` file is not a valid TOML file during plugin loading."""

    code = "INVALID_PLUGIN_PYPROJECT_FILE_TOML_ERROR"


class InvalidPluginPyProjectFileDependencyError(
    PluginLoadingError,
    ext_excs.InvalidExtensionPyProjectFileDependencyError,
):
    """Raised when the `pyproject.toml` file contains an invalid dependency entry during
    plugin loading.
    """

    code = "INVALID_PLUGIN_PYPROJECT_FILE_DEPENDENCY_ERROR"


class InvalidPluginDirectoryStructureError(
    PluginLoadingError,
    ext_excs.InvalidExtensionDirectoryStructureError,
):
    """Base exception for all errors that occur due to an invalid plugin directory
    structure during plugin loading.
    """

    code = "INVALID_PLUGIN_DIRECTORY_STRUCTURE_ERROR"


class PluginManifestFileNotFoundError(
    InvalidPluginDirectoryStructureError,
    ext_excs.ExtensionManifestFileNotFoundError,
):
    """Raised when the plugin manifest file is not found in the plugin
    directory during plugin loading.
    """

    code = "PLUGIN_MANIFEST_FILE_NOT_FOUND_ERROR"


class PluginEntryPointModuleNotFoundError(
    InvalidPluginDirectoryStructureError,
    ext_excs.ExtensionEntryPointModuleNotFoundError,
):
    """Raised when the plugin entry point module specified in the manifest file is not
    found in the plugin directory during plugin loading.
    """

    code = "PLUGIN_ENTRY_POINT_MODULE_NOT_FOUND_ERROR"


class InvalidPluginImplementationError(
    PluginLoadingError,
    ext_excs.InvalidExtensionImplementationError,
):
    """Base exception for all errors that occur due to the plugin not implementing
    the required interface during plugin loading.
    """

    code = "INVALID_PLUGIN_IMPLEMENTATION_ERROR"


class PluginSymbolNotFoundError(
    InvalidPluginImplementationError,
    ext_excs.ExtensionSymbolNotFoundError,
):
    """Raised when the plugin symbol name specified in the manifest file is not found in
    the plugin entry point module during plugin loading.
    """

    code = "PLUGIN_SYMBOL_NOT_FOUND_ERROR"


class PluginInterfaceError(
    InvalidPluginImplementationError,
    ext_excs.ExtensionInterfaceError,
):
    """Raised when the plugin class does not implement the required interface during
    plugin loading.
    """

    code = "PLUGIN_INTERFACE_ERROR"


class InternalPluginError(
    InvalidPluginImplementationError,
    ext_excs.InternalExtensionError,
):
    """Raised when an unhandled exception from within the plugin is raised during plugin
    loading.
    """

    code = "INTERNAL_PLUGIN_ERROR"


class IncompatiblePluginFrameworkVersionError(
    PluginLoadingError,
    ext_excs.IncompatibleExtensionFrameworkVersionError,
):
    """Raised when a plugin's required framework version is incompatible with the current
    framework version during plugin loading.
    """

    code = "INCOMPATIBLE_PLUGIN_FRAMEWORK_VERSION_ERROR"


class PluginAlreadyRegisteredError(
    PluginLoadingError,
    ext_excs.ExtensionAlreadyRegisteredError,
):
    """Raised when a plugin with the same ID is already registered in the plugins service
    during plugin loading.
    """

    code = "PLUGIN_ALREADY_REGISTERED_ERROR"


class DuplicatePluginLabelError(
    PluginLoadingError,
    ext_excs.DuplicateExtensionLabelError,
):
    """Raised when the label provided in the plugin's definition is already in use by
    another plugin during plugin loading.
    """

    code = "DUPLICATE_PLUGIN_LABEL_ERROR"


class PluginDependencyError(
    PluginsServiceError,
    ext_excs.ExtensionDependencyError,
):
    """Base exception for all errors that occur during the resolution of plugin
    dependencies.
    """

    code = "PLUGIN_DEPENDENCY_ERROR"

    _EXTENSION_TYPE = "plugin"


class ThirdPartyDependencyNotFoundError(
    PluginDependencyError,
    ext_excs.ThirdPartyDependencyNotFoundError,
):
    """Raised when a third-party dependency required by a plugin is not installed during
    plugin dependency resolution.
    """

    code = "THIRD_PARTY_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleThirdPartyDependencyVersionError(
    PluginDependencyError,
    ext_excs.IncompatibleThirdPartyDependencyVersionError,
):
    """Raised when a third-party dependency's installed version is incompatible with the
    version required by the plugin during plugin dependency resolution.
    """

    code = "INCOMPATIBLE_THIRD_PARTY_DEPENDENCY_VERSION_ERROR"


class ExtensionDependencyNotFoundError(
    PluginDependencyError,
    ext_excs.ExtensionDependencyNotFoundError,
):
    """Raised when a plugin dependency required by the plugin is not found in the plugins
    service during plugin dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleExtensionDependencyVersionError(
    PluginDependencyError,
    ext_excs.IncompatibleExtensionDependencyVersionError,
):
    """Raised when a plugin dependency's version is incompatible with the version required
    by the plugin during plugin dependency resolution.
    """

    code = "INCOMPATIBLE_EXTENSION_DEPENDENCY_VERSION_ERROR"


class PluginDependsOnInvalidExtensionDependencyError(
    PluginDependencyError,
    ext_excs.ExtensionDependsOnInvalidExtensionDependencyError,
):
    """Raised when a plugin depends on another plugin that itself has invalid dependencies
    during plugin dependency resolution.
    """

    code = "PLUGIN_DEPENDS_ON_INVALID_EXTENSION_DEPENDENCY_ERROR"


class PluginDependencyCycleError(
    PluginDependencyError,
    ext_excs.ExtensionDependencyCycleError,
):
    """Raised when a plugin is part of a dependency cycle during plugin
    dependency resolution.
    """

    code = "PLUGIN_DEPENDENCY_CYCLE_ERROR"


class ConflictingPluginLabelError(
    PluginDependencyError,
    ext_excs.ConflictingExtensionLabelError,
):
    """Raised during plugin dependency resolution when a plugin's label is also
    used by another plugin in the same load or by one that is already loaded.
    """

    code = "CONFLICTING_PLUGIN_LABEL_ERROR"


class ExtensionDependencyNotRunningError(
    PluginDependencyError,
    ext_excs.ExtensionDependencyNotRunningError,
):
    """Raised when a plugin dependency required by the plugin is present but not currently
    running during plugin dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_RUNNING_ERROR"


class PluginUnloadingError(PluginsServiceError):
    """Base exception for all errors that occur during the unloading of a plugin."""

    code = "PLUGIN_UNLOADING_ERROR"


class PluginStopTimeoutError(PluginUnloadingError):
    """Raised when the plugin fails to stop within the specified timeout period during
    plugin unloading.
    """

    code = "PLUGIN_STOP_TIMEOUT_ERROR"

    def __init__(self, plugin_str: str):
        super().__init__(
            message=(
                f"Failed to unload plugin '{plugin_str}'. The plugin timed out while "
                f"attempting to stop it before unloading."
            ),
        )


class PluginDiscoveryFileSystemError(
    PluginsServiceError,
    ext_excs.ExtensionDiscoveryFileSystemError,
):
    """Raised when a recursive filesystem scan for plugins fails at the filesystem level."""

    code = "PLUGIN_DISCOVERY_FILE_SYSTEM_ERROR"


class PluginRequiresServerRestartError(PluginUnloadingError):
    """Raised when unloading or reloading is attempted on a plugin that registered
    HTTP routes or mounts and therefore requires a full server restart.
    """

    code = "PLUGIN_REQUIRES_SERVER_RESTART_ERROR"

    def __init__(self, plugin_str: str):
        super().__init__(
            message=(
                f"Plugin {plugin_str} registered HTTP routes/mounts. A server restart "
                "is required to unload or reload it."
            )
        )


class PluginSetupError(PluginLoadingError):
    """Raised when a plugin fails while running its `on_setup` hook during loading."""

    code = "PLUGIN_SETUP_ERROR"

    def __init__(
        self,
        plugin_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to load plugin '{plugin_str}'. An error occurred "
                f"while the plugin was setting up: {error_message}"
            ),
            detail=detail,
        )


class PluginTeardownError(PluginUnloadingError):
    """Raised when a plugin fails while running its `on_teardown` hook during unloading."""

    code = "PLUGIN_TEARDOWN_ERROR"

    def __init__(
        self,
        plugin_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to unload plugin '{plugin_str}'. An error occurred "
                f"while the plugin was tearing down: {error_message}"
            ),
            detail=detail,
        )
