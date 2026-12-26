"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`ExtensionsServiceError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionsServiceError]
        - [`ExtensionLoadingError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionLoadingError]
            - [`InvalidExtensionManifestFileError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionManifestFileError]
                - [`InvalidExtensionManifestFileJSONError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionManifestFileJSONError]
                - [`InvalidExtensionManifestFileSchemaError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionManifestFileSchemaError]
            - [`InvalidExtensionPyProjectFileError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionPyProjectFileError]
            - [`InvalidExtensionPyProjectFileTOMLError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionPyProjectFileTOMLError]
            - [`InvalidExtensionPyProjectFileDependencyError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionPyProjectFileDependencyError]
            - [`InvalidExtensionDirectoryStructureError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionDirectoryStructureError]
                - [`ExtensionManifestFileNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionManifestFileNotFoundError]
                - [`ExtensionEntryPointModuleNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionEntryPointModuleNotFoundError]
            - [`InvalidExtensionImplementationError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InvalidExtensionImplementationError]
                - [`ExtensionSymbolNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionSymbolNotFoundError]
                - [`ExtensionInterfaceError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionInterfaceError]
                - [`InternalExtensionError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.InternalExtensionError]
            - [`IncompatibleExtensionFrameworkVersionError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.IncompatibleExtensionFrameworkVersionError]
            - [`ExtensionAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionAlreadyRegisteredError]
            - [`DuplicateExtensionLabelError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.DuplicateExtensionLabelError]
        - [`ExtensionDependencyError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionDependencyError]
            - [`ThirdPartyDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ThirdPartyDependencyNotFoundError]
            - [`IncompatibleThirdPartyDependencyVersionError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.IncompatibleThirdPartyDependencyVersionError]
            - [`ExtensionDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionDependencyNotFoundError]
            - [`IncompatibleExtensionDependencyVersionError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.IncompatibleExtensionDependencyVersionError]
            - [`ExtensionDependsOnInvalidExtensionDependencyError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionDependsOnInvalidExtensionDependencyError]
            - [`ExtensionDependencyCycleError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionDependencyCycleError]
            - [`ConflictingExtensionLabelError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ConflictingExtensionLabelError]
        - [`ExtensionNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionNotFoundError]
            - [`ExtensionLabelNotFoundError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionLabelNotFoundError]
        - [`ExtensionHasDependentsError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionHasDependentsError]
        - [`ExtensionUnloadInProgressError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionUnloadInProgressError]
        - [`ExtensionStillStartingError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionStillStartingError]
        - [`ExtensionRequiresServerRestartError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionRequiresServerRestartError]
        - [`ExtensionsServiceShuttingDownError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionsServiceShuttingDownError]
        - [`ExtensionDiscoveryFileSystemError`][consortium.server.exceptions.service_exceptions.extensions_service_exceptions.ExtensionDiscoveryFileSystemError]
"""

from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class ExtensionsServiceError(BaseServiceError):
    """Base exception for all errors that occur within the extensions service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "EXTENSIONS_SERVICE_ERROR"

    _EXTENSION_TYPE = "extension"
    _MESSAGE_TEMPLATE = ""  # Holds the pure template string
    # Holds the template string that has the $EXTENSION_TYPE$ placeholder string
    # replaced by the particular extension type.
    _MESSAGE = ""

    def __init__(self, **kwargs):
        super().__init__(message=self._MESSAGE.format(**kwargs))

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        cls._MESSAGE = cls._MESSAGE_TEMPLATE.replace(
            "$EXTENSION_TYPE$",
            cls._EXTENSION_TYPE.lower(),
        )


class ExtensionLoadingError(ExtensionsServiceError):
    """Base exception for all errors that occur during the loading of an extension."""

    code = "EXTENSION_LOADING_ERROR"


class InvalidExtensionManifestFileError(ExtensionLoadingError):
    """Base exception for all errors that occur due to an invalid extension manifest
    file during extension loading.
    """

    code = "INVALID_EXTENSION_MANIFEST_FILE_ERROR"


class InvalidExtensionManifestFileJSONError(
    InvalidExtensionManifestFileError,
):
    """Raised when the extension manifest file is not valid JSON during extension
    loading.
    """

    code = "INVALID_EXTENSION_MANIFEST_FILE_JSON_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The $EXTENSION_TYPE$ manifest file is not a valid JSON "
        "file."
    )

    def __init__(self, extension_directory: str):
        super().__init__(extension_directory=extension_directory)


class InvalidExtensionManifestFileSchemaError(
    InvalidExtensionManifestFileError,
):
    """Raised when the extension manifest file does not conform to the expected JSON
    schema during extension loading.
    """

    code = "INVALID_EXTENSION_MANIFEST_FILE_SCHEMA_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The $EXTENSION_TYPE$ manifest file does not conform to the "
        "expected JSON schema. {json_schema_error_message}"
    )

    def __init__(self, extension_directory: str, json_schema_error_message: str):
        super().__init__(
            extension_directory=extension_directory,
            json_schema_error_message=json_schema_error_message,
        )


class InvalidExtensionPyProjectFileError(ExtensionLoadingError):
    """Base exception for all errors that occur due to an invalid `pyproject.toml` file
    during extension loading.
    """

    code = "INVALID_EXTENSION_PYPROJECT_FILE_ERROR"


class InvalidExtensionPyProjectFileTOMLError(ExtensionLoadingError):
    """Raised when the `pyproject.toml` file is not a valid TOML file during extension loading."""

    code = "INVALID_EXTENSION_PYPROJECT_FILE_TOML_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The `pyproject.toml` file provided is not a valid TOML file."
    )

    def __init__(self, extension_directory: str):
        super().__init__(extension_directory=extension_directory)


class InvalidExtensionPyProjectFileDependencyError(ExtensionLoadingError):
    """Raised when the `pyproject.toml` file contains an invalid dependency entry during
    extension loading.
    """

    code = "INVALID_EXTENSION_PYPROJECT_FILE_DEPENDENCY_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The `pyproject.toml` file provided contains the invalid dependency "
        "entry '{invalid_dependency_entry}'. Check that the dependency "
        "parameter contains entries conforming to PEP 508."
    )

    def __init__(self, extension_directory: str, invalid_dependency_entry: str):
        super().__init__(
            extension_directory=extension_directory,
            invalid_dependency_entry=invalid_dependency_entry,
        )


class InvalidExtensionDirectoryStructureError(ExtensionLoadingError):
    """Base exception for all errors that occur due to an invalid extension directory
    structure during extension loading.
    """

    code = "INVALID_EXTENSION_DIRECTORY_STRUCTURE_ERROR"


class ExtensionManifestFileNotFoundError(
    InvalidExtensionDirectoryStructureError,
):
    """Raised when the extension manifest file is not found in the extension
    directory during extension loading.
    """

    code = "EXTENSION_MANIFEST_FILE_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The $EXTENSION_TYPE$ manifest file was not found in its "
        "root directory. Create a manifest file (`manifest.json`) in the root "
        "directory containing your $EXTENSION_TYPE$."
    )

    def __init__(self, extension_directory: str):
        super().__init__(extension_directory=extension_directory)


class ExtensionEntryPointModuleNotFoundError(
    InvalidExtensionDirectoryStructureError,
):
    """Raised when the extension entry point module specified in the manifest file is
    not found in the extension directory during extension loading.
    """

    code = "EXTENSION_ENTRY_POINT_MODULE_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The entry point module '{entry_point_module}' specified in the "
        "$EXTENSION_TYPE$ manifest file was not found. Check that the module "
        "specified in the entry point parameter exists."
    )

    def __init__(self, extension_directory: str, entry_point_module: str):
        super().__init__(
            extension_directory=extension_directory,
            entry_point_module=entry_point_module,
        )


class InvalidExtensionImplementationError(ExtensionLoadingError):
    """Base exception for all errors that occur due to the extension not implementing
    the required interface during extension loading.
    """

    code = "INVALID_EXTENSION_IMPLEMENTATION_ERROR"


class ExtensionSymbolNotFoundError(InvalidExtensionImplementationError):
    """Raised when the extension symbol name specified in the manifest file is not found
    in the extension entry point module during extension loading.
    """

    code = "EXTENSION_SYMBOL_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load $EXTENSION_TYPE$ at '{extension_directory}'. The "
        "entry point symbol '{entry_point_symbol}' specified in the $EXTENSION_TYPE$ "
        "manifest file was not found within the entry point module "
        "'{entry_point_module}'. Check that the class specified in the `entry_points` "
        "parameter exists for the module specified."
    )

    def __init__(
        self,
        extension_directory: str,
        entry_point_symbol: str,
        entry_point_module: str,
    ):
        super().__init__(
            extension_directory=extension_directory,
            entry_point_symbol=entry_point_symbol,
            entry_point_module=entry_point_module,
        )


class ExtensionInterfaceError(InvalidExtensionImplementationError):
    """Raised when the extension class does not implement the required interface during
    extension loading.
    """

    code = "EXTENSION_INTERFACE_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. "
        "The entry point symbol '{entry_point_symbol}' in the $EXTENSION_TYPE$ does "
        "not implement the required interface. Check that the symbol specified "
        "inherits from the appropriate base class."
    )

    def __init__(
        self,
        extension_directory: str,
        entry_point_symbol: str,
    ):
        super().__init__(
            extension_directory=extension_directory,
            entry_point_symbol=entry_point_symbol,
        )


class InternalExtensionError(InvalidExtensionImplementationError):
    """Raised when an unhandled exception from within the extension is raised during extension
    loading.
    """

    code = "INTERNAL_EXTENSION_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}'. An "
        "unhandled exception occurred while loading the $EXTENSION_TYPE$: "
        "{internal_error_message}"
    )

    def __init__(
        self,
        extension_directory: str,
        internal_error_message: str,
    ):
        super().__init__(
            extension_directory=extension_directory,
            internal_error_message=internal_error_message,
        )


class IncompatibleExtensionFrameworkVersionError(ExtensionLoadingError):
    """Raised when an extension's required framework version is incompatible with the current
    framework version during extension loading.
    """

    code = "INCOMPATIBLE_EXTENSION_FRAMEWORK_VERSION_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}'. The $EXTENSION_TYPE$ "
        "requires a framework version of '{required_version}' which is incompatible "
        "with the current framework version '{current_version}'."
    )

    def __init__(
        self,
        extension_str: str,
        required_version: str,
        current_version: str,
    ):
        super().__init__(
            extension_str=extension_str,
            required_version=required_version,
            current_version=current_version,
        )


class ExtensionAlreadyRegisteredError(ExtensionLoadingError):
    """Raised when an extension with the same ID is already registered in the extensions service
    during extension loading.
    """

    code = "EXTENSION_ALREADY_REGISTERED_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to register the $EXTENSION_TYPE$ '{extension_str}'. A $EXTENSION_TYPE$ "
        "with the same ID '{extension_id}' has already been registered in the "
        "$EXTENSION_TYPE$s service."
    )

    def __init__(self, extension_str: str, extension_id: str):
        super().__init__(
            extension_str=extension_str,
            extension_id=extension_id,
        )


class DuplicateExtensionLabelError(ExtensionLoadingError):
    """Raised when the label provided in the extension's definition is already in use by
    another extension during extension loading.
    """

    code = "DUPLICATE_EXTENSION_LABEL_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to register the $EXTENSION_TYPE$ '{extension_str}'. A $EXTENSION_TYPE$ "
        "with the same label '{label}' has already been registered in the "
        "$EXTENSION_TYPE$s service. Check that you are not registering an already "
        "registered $EXTENSION_TYPE$ or that the $EXTENSION_TYPE$ you are registering "
        "has a unique label."
    )

    def __init__(self, extension_str: str, label: str):
        super().__init__(
            extension_str=extension_str,
            label=label,
        )


class ExtensionDependencyError(ExtensionsServiceError):
    """Base exception for all errors that occur during the resolution of extension
    dependencies.
    """

    code = "EXTENSION_DEPENDENCY_ERROR"


class ThirdPartyDependencyNotFoundError(ExtensionDependencyError):
    """Raised when a third-party dependency required by an extension is not installed during
    extension dependency resolution.
    """

    code = "THIRD_PARTY_DEPENDENCY_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_directory}' due to a "
        "dependency error. The third-party dependency '{third_party_dependency_name}' "
        "is required but not installed. Either install that dependency or remove it "
        "from the $EXTENSION_TYPE$'s definition."
    )

    def __init__(
        self,
        extension_directory: str,
        third_party_dependency_name: str,
    ):
        super().__init__(
            extension_directory=extension_directory,
            third_party_dependency_name=third_party_dependency_name,
        )


class IncompatibleThirdPartyDependencyVersionError(ExtensionDependencyError):
    """Raised when a third-party dependency's installed version is incompatible with the
    version required by the extension during extension dependency resolution.
    """

    code = "INCOMPATIBLE_THIRD_PARTY_DEPENDENCY_VERSION_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ at '{extension_directory}' due to a "
        "dependency error. The $EXTENSION_TYPE$ requires the third-party dependency "
        "'{third_party_dependency_name}' of version '{required_version}' but version "
        "'{installed_version}' was found. Either install the dependency of the correct "
        "version or change the dependency version in the $EXTENSION_TYPE$'s definition."
    )

    def __init__(
        self,
        extension_directory: str,
        third_party_dependency_name: str,
        required_version: str,
        installed_version: str,
    ):
        super().__init__(
            extension_directory=extension_directory,
            third_party_dependency_name=third_party_dependency_name,
            required_version=required_version,
            installed_version=installed_version,
        )


class ExtensionDependencyNotFoundError(ExtensionDependencyError):
    """Raised when an extension dependency required by the extension is not found in the
    extensions service during extension dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}' due to a dependency error. "
        "The extension dependency '{missing_dependency}' is required but not "
        "installed. Either install that dependency or remove it from the $EXTENSION_TYPE$'s "
        "definition."
    )

    def __init__(
        self,
        extension_str: str,
        missing_dependency: str,
    ):
        super().__init__(
            extension_str=extension_str,
            missing_dependency=missing_dependency,
        )


class IncompatibleExtensionDependencyVersionError(ExtensionDependencyError):
    """Raised when an extension dependency's version is incompatible with the version required
    by the extension during extension dependency resolution.
    """

    code = "INCOMPATIBLE_EXTENSION_DEPENDENCY_VERSION_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}' due to a dependency error. "
        "The $EXTENSION_TYPE$ requires the extension dependency '{incompatible_dependency}' of "
        "version '{required_version}' but version '{installed_version}' is installed. "
        "Either install the dependency of the correct version or change the dependency "
        "version in the $EXTENSION_TYPE$'s definition."
    )

    def __init__(
        self,
        extension_str: str,
        incompatible_dependency: str,
        required_version: str,
        installed_version: str,
    ):
        super().__init__(
            extension_str=extension_str,
            incompatible_dependency=incompatible_dependency,
            required_version=required_version,
            installed_version=installed_version,
        )


class ExtensionDependsOnInvalidExtensionDependencyError(ExtensionDependencyError):
    """Raised when an extension depends on another extension that itself has invalid dependencies
    during extension dependency resolution.
    """

    code = "EXTENSION_DEPENDS_ON_INVALID_EXTENSION_DEPENDENCY_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}' due to a dependency error. The "
        "extension dependency '{invalid_dependency}' that the $EXTENSION_TYPE$ depends on is "
        "invalid."
    )

    def __init__(
        self,
        extension_str: str,
        invalid_dependency: str,
    ):
        super().__init__(
            extension_str=extension_str,
            invalid_dependency=invalid_dependency,
        )


class ExtensionDependencyCycleError(ExtensionDependencyError):
    """Raised when an extension is part of a dependency cycle during extension dependency
    resolution.
    """

    code = "EXTENSION_DEPENDENCY_CYCLE_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}' due to a dependency error. "
        "The $EXTENSION_TYPE$ is part of the dependency cycle '{dependency_cycle}'. "
        "Remove one of the dependencies in the cycle."
    )

    def __init__(
        self,
        extension_str: str,
        dependency_cycle: str,
    ):
        super().__init__(
            extension_str=extension_str,
            dependency_cycle=dependency_cycle,
        )


class ConflictingExtensionLabelError(ExtensionDependencyError):
    """Raised during extension dependency resolution when an extension's label is also used
    by another extension in the same load or by one that is already loaded.
    """

    code = "CONFLICTING_EXTENSION_LABEL_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to load the $EXTENSION_TYPE$ '{extension_str}'. Its label '{label}' is "
        "also used by '{conflicting_extension_str}'. Labels must be unique: give one of "
        "them a different label or remove one of them."
    )

    def __init__(
        self,
        extension_str: str,
        label: str,
        conflicting_extension_str: str,
    ):
        super().__init__(
            extension_str=extension_str,
            label=label,
            conflicting_extension_str=conflicting_extension_str,
        )


class ExtensionNotFoundError(ExtensionsServiceError):
    """Raised when the requested extension with the provided extension ID was not found in the
    extensions service.
    """

    code = "EXTENSION_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to find the requested $EXTENSION_TYPE$. No $EXTENSION_TYPE$ was found "
        "with the provided $EXTENSION_TYPE$ ID '{extension_id}'."
    )

    def __init__(self, extension_id: str):
        super().__init__(extension_id=extension_id)


class ExtensionLabelNotFoundError(ExtensionNotFoundError):
    """Raised when the requested extension with the provided label was not found in the
    extensions service.

    Extensions are looked up by label when they are not tied to one kind of extension, so
    the identifier in the message is the label, not an extension ID.
    """

    code = "EXTENSION_LABEL_NOT_FOUND_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to find the requested $EXTENSION_TYPE$. No $EXTENSION_TYPE$ was found "
        "with the provided $EXTENSION_TYPE$ label '{label}'."
    )

    def __init__(self, label: str):
        # Skips `ExtensionNotFoundError.__init__`, which takes an extension ID.
        super(ExtensionNotFoundError, self).__init__(label=label)


class ExtensionHasDependentsError(ExtensionsServiceError):
    """Raised when an extension cannot be unloaded because other extensions that are
    loaded, or being loaded, depend on it.
    """

    code = "EXTENSION_HAS_DEPENDENTS_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to unload the $EXTENSION_TYPE$ '{extension_str}'. The following "
        "extensions depend on it: {dependents}. Unload them first."
    )

    def __init__(self, extension_str: str, dependents: str):
        super().__init__(extension_str=extension_str, dependents=dependents)


class ExtensionUnloadInProgressError(ExtensionsServiceError):
    """Raised when an extension cannot be unloaded because it is already being
    unloaded.
    """

    code = "EXTENSION_UNLOAD_IN_PROGRESS_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to unload the $EXTENSION_TYPE$ '{extension_str}'. It is already being "
        "unloaded."
    )

    def __init__(self, extension_str: str):
        super().__init__(extension_str=extension_str)


class ExtensionStillStartingError(ExtensionsServiceError):
    """Raised when an extension cannot be unloaded because it is still starting and did
    not finish within the unload's timeout.
    """

    code = "EXTENSION_STILL_STARTING_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to unload the $EXTENSION_TYPE$ '{extension_str}'. It was still starting "
        "after {timeout} second(s), so it cannot be stopped yet. Try again once it has "
        "started, or force the unload."
    )

    def __init__(self, extension_str: str, timeout: float | None):
        super().__init__(extension_str=extension_str, timeout=timeout)


class ExtensionRequiresServerRestartError(ExtensionsServiceError):
    """Raised when unloading or reloading is attempted on an extension that registered
    HTTP routes or mounts and therefore requires a full server restart.
    """

    code = "EXTENSION_REQUIRES_SERVER_RESTART_ERROR"

    _MESSAGE_TEMPLATE = (
        "The $EXTENSION_TYPE$ '{label}' registered HTTP routes/mounts. A server restart "
        "is required to unload or reload it."
    )

    def __init__(self, label: str):
        super().__init__(label=label)


class ExtensionsServiceShuttingDownError(ExtensionsServiceError):
    """Raised when an extension is loaded, started, unloaded or reloaded after the
    extensions service began shutting down.
    """

    code = "EXTENSIONS_SERVICE_SHUTTING_DOWN_ERROR"

    _MESSAGE_TEMPLATE = (
        "The server is shutting down, so "
        "$EXTENSION_TYPE$s can no longer be loaded, started, unloaded or reloaded."
    )

    def __init__(self):
        super().__init__()


class ExtensionDiscoveryFileSystemError(ExtensionsServiceError):
    """Raised when a recursive filesystem scan for extensions fails at the filesystem level.

    Covers the whole-directory scan performed while discovering extensions (for
    example, scanning a framework extensions directory to find every plugin,
    agent profile, agent handler, event hook, or listener profile living under it),
    not the loading of an individual extension that has already been found. A scan
    failure aborts discovery entirely, so it is never one of the per-extension
    errors collected while a directory is being loaded.
    """

    code = "EXTENSION_DISCOVERY_FILE_SYSTEM_ERROR"

    def __init__(self, operation: str, path: str, underlying_error: str):
        # Bypasses ExtensionsServiceError's templated $EXTENSION_TYPE$ message
        # construction (calls BaseServiceError.__init__ directly) because this error
        # is not about a single extension, it is about the directory scan itself, and
        # it needs a populated `detail` which the templated pattern does not build.
        # This also plugs it into the shared `wrap_filesystem_errors` context manager
        # in `consortium.server.utils.filesystem_utils`, which calls
        # `error_type(operation=, path=, underlying_error=)`.
        BaseServiceError.__init__(
            self,
            message=(
                f"Failed to {operation} at the path '{path}'. The underlying "
                f"filesystem operation failed. {underlying_error}"
            ),
            detail={
                "operation": operation,
                "path": path,
                "underlying_error": underlying_error,
            },
        )
