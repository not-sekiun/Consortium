"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`EventHooksServiceError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHooksServiceError]
        - [`EventHookNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookNotFoundError]
        - [`EventHookLoadingError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookLoadingError]
            - [`InvalidEventHookManifestFileError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookManifestFileError]
                - [`InvalidEventHookManifestFileJSONError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookManifestFileJSONError]
                - [`InvalidEventHookManifestFileSchemaError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookManifestFileSchemaError]
            - [`InvalidEventHookPyProjectFileError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookPyProjectFileError]
            - [`InvalidEventHookPyProjectFileTOMLError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookPyProjectFileTOMLError]
            - [`InvalidEventHookPyProjectFileDependencyError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookPyProjectFileDependencyError]
            - [`InvalidEventHookDirectoryStructureError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookDirectoryStructureError]
                - [`EventHookManifestFileNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookManifestFileNotFoundError]
                - [`EventHookEntryPointModuleNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookEntryPointModuleNotFoundError]
            - [`InvalidEventHookImplementationError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InvalidEventHookImplementationError]
                - [`EventHookSymbolNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookSymbolNotFoundError]
                - [`EventHookInterfaceError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookInterfaceError]
                - [`InternalEventHookError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.InternalEventHookError]
            - [`IncompatibleEventHookFrameworkVersionError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.IncompatibleEventHookFrameworkVersionError]
            - [`EventHookAlreadyRegisteredError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookAlreadyRegisteredError]
            - [`DuplicateEventHookLabelError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.DuplicateEventHookLabelError]
        - [`EventHookDependencyError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookDependencyError]
            - [`ThirdPartyDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.ThirdPartyDependencyNotFoundError]
            - [`IncompatibleThirdPartyDependencyVersionError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.IncompatibleThirdPartyDependencyVersionError]
            - [`ExtensionDependencyNotFoundError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.ExtensionDependencyNotFoundError]
            - [`IncompatibleExtensionDependencyVersionError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.IncompatibleExtensionDependencyVersionError]
            - [`EventHookDependsOnInvalidExtensionDependencyError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookDependsOnInvalidExtensionDependencyError]
            - [`EventHookDependencyCycleError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookDependencyCycleError]
            - [`ConflictingEventHookLabelError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.ConflictingEventHookLabelError]
            - [`ExtensionDependencyNotRunningError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.ExtensionDependencyNotRunningError]
        - [`EventHookOperationError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookOperationError]
            - [`EventHookSetupError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookSetupError]
            - [`EventHookTriggerError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookTriggerError]
            - [`EventHookTeardownError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookTeardownError]
        - [`EventHookDiscoveryFileSystemError`][consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions.EventHookDiscoveryFileSystemError]

The loading, dependency, and registry exceptions below carry no `__init__` of their own: they
are constructed by the shared extension loader/registry pipeline with the generic extension
keyword arguments (`extension_directory`, `extension_str`, `extension_id`, ...) inherited from
their `extensions_service_exceptions` base. Only the operation errors, which are raised directly
by the event hook registry with a bespoke message, define their own constructor.
`EventHookDiscoveryFileSystemError` also carries no `__init__` of its own: it inherits the
`operation`/`path`/`underlying_error` constructor from `ExtensionDiscoveryFileSystemError` so it
plugs directly into the shared `wrap_filesystem_errors` helper.
"""

from pydantic import JsonValue

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class EventHooksServiceError(BaseServiceError):
    """Base exception for all errors that occur within the event hooks service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "EVENT_HOOKS_SERVICE_ERROR"


class EventHookNotFoundError(
    EventHooksServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested event hook with the provided event hook ID was not found in the
    event hooks service.
    """

    code = "EVENT_HOOK_NOT_FOUND_ERROR"
    _EXTENSION_TYPE = "event hook"


class EventHookLoadingError(
    EventHooksServiceError,
    ext_excs.ExtensionLoadingError,
):
    """Base exception for all errors that occur during the loading of an event hook."""

    code = "EVENT_HOOK_LOADING_ERROR"
    _EXTENSION_TYPE = "event hook"


class InvalidEventHookManifestFileError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionManifestFileError,
):
    """Base exception for all errors that occur due to an invalid event hook manifest
    file during event hook loading.
    """

    code = "INVALID_EVENT_HOOK_MANIFEST_FILE_ERROR"


class InvalidEventHookManifestFileJSONError(
    InvalidEventHookManifestFileError,
    ext_excs.InvalidExtensionManifestFileJSONError,
):
    """Raised when the event hook manifest file is not valid JSON during event hook
    loading.
    """

    code = "INVALID_EVENT_HOOK_MANIFEST_FILE_JSON_ERROR"


class InvalidEventHookManifestFileSchemaError(
    InvalidEventHookManifestFileError,
    ext_excs.InvalidExtensionManifestFileSchemaError,
):
    """Raised when the event hook manifest file does not conform to the expected JSON
    schema during event hook loading.
    """

    code = "INVALID_EVENT_HOOK_MANIFEST_FILE_SCHEMA_ERROR"


class InvalidEventHookPyProjectFileError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionPyProjectFileError,
):
    """Base exception for all errors that occur due to an invalid `pyproject.toml` file
    during event hook loading.
    """

    code = "INVALID_EVENT_HOOK_PYPROJECT_FILE_ERROR"


class InvalidEventHookPyProjectFileTOMLError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionPyProjectFileTOMLError,
):
    """Raised when the `pyproject.toml` file is not a valid TOML file during event hook loading."""

    code = "INVALID_EVENT_HOOK_PYPROJECT_FILE_TOML_ERROR"


class InvalidEventHookPyProjectFileDependencyError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionPyProjectFileDependencyError,
):
    """Raised when the `pyproject.toml` file contains an invalid dependency entry during
    event hook loading.
    """

    code = "INVALID_EVENT_HOOK_PYPROJECT_FILE_DEPENDENCY_ERROR"


class InvalidEventHookDirectoryStructureError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionDirectoryStructureError,
):
    """Base exception for all errors that occur due to an invalid event hook directory
    structure during event hook loading.
    """

    code = "INVALID_EVENT_HOOK_DIRECTORY_STRUCTURE_ERROR"


class EventHookManifestFileNotFoundError(
    InvalidEventHookDirectoryStructureError,
    ext_excs.ExtensionManifestFileNotFoundError,
):
    """Raised when the event hook manifest file is not found in the event hook
    directory during event hook loading.
    """

    code = "EVENT_HOOK_MANIFEST_FILE_NOT_FOUND_ERROR"


class EventHookEntryPointModuleNotFoundError(
    InvalidEventHookDirectoryStructureError,
    ext_excs.ExtensionEntryPointModuleNotFoundError,
):
    """Raised when the event hook entry point module specified in the manifest file
    is not found in the event hook directory during event hook loading.
    """

    code = "EVENT_HOOK_ENTRY_POINT_MODULE_NOT_FOUND_ERROR"


class InvalidEventHookImplementationError(
    EventHookLoadingError,
    ext_excs.InvalidExtensionImplementationError,
):
    """Base exception for all errors that occur due to the event hook not implementing
    the required interface during event hook loading.
    """

    code = "INVALID_EVENT_HOOK_IMPLEMENTATION_ERROR"


class EventHookSymbolNotFoundError(
    InvalidEventHookImplementationError,
    ext_excs.ExtensionSymbolNotFoundError,
):
    """Raised when the event hook symbol name specified in the manifest file is not
    found in the event hook entry point module during event hook loading.
    """

    code = "EVENT_HOOK_SYMBOL_NOT_FOUND_ERROR"


class EventHookInterfaceError(
    InvalidEventHookImplementationError,
    ext_excs.ExtensionInterfaceError,
):
    """Raised when the event hook class does not implement the required interface during
    event hook loading.
    """

    code = "EVENT_HOOK_INTERFACE_ERROR"


class InternalEventHookError(
    InvalidEventHookImplementationError,
    ext_excs.InternalExtensionError,
):
    """Raised when an unhandled exception from within the event hook is raised during event hook
    loading.
    """

    code = "INTERNAL_EVENT_HOOK_ERROR"


class IncompatibleEventHookFrameworkVersionError(
    EventHookLoadingError,
    ext_excs.IncompatibleExtensionFrameworkVersionError,
):
    """Raised when an event hook's required framework version is incompatible with the current
    framework version during event hook loading.
    """

    code = "INCOMPATIBLE_EVENT_HOOK_FRAMEWORK_VERSION_ERROR"


class EventHookAlreadyRegisteredError(
    EventHookLoadingError,
    ext_excs.ExtensionAlreadyRegisteredError,
):
    """Raised when an event hook with the same ID is already registered in the event hooks service
    during event hook loading.
    """

    code = "EVENT_HOOK_ALREADY_REGISTERED_ERROR"


class DuplicateEventHookLabelError(
    EventHookLoadingError,
    ext_excs.DuplicateExtensionLabelError,
):
    """Raised when the label provided in the event hook's definition is already in use by
    another event hook during event hook loading.
    """

    code = "DUPLICATE_EVENT_HOOK_LABEL_ERROR"


class EventHookDependencyError(
    EventHooksServiceError,
    ext_excs.ExtensionDependencyError,
):
    """Base exception for all errors that occur during the resolution of event hook
    dependencies.
    """

    code = "EVENT_HOOK_DEPENDENCY_ERROR"
    _EXTENSION_TYPE = "event hook"


class ThirdPartyDependencyNotFoundError(
    EventHookDependencyError,
    ext_excs.ThirdPartyDependencyNotFoundError,
):
    """Raised when a third-party dependency required by an event hook is not installed during
    event hook dependency resolution.
    """

    code = "THIRD_PARTY_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleThirdPartyDependencyVersionError(
    EventHookDependencyError,
    ext_excs.IncompatibleThirdPartyDependencyVersionError,
):
    """Raised when a third-party dependency's installed version is incompatible with the
    version required by the event hook during event hook dependency resolution.
    """

    code = "INCOMPATIBLE_THIRD_PARTY_DEPENDENCY_VERSION_ERROR"


class ExtensionDependencyNotFoundError(
    EventHookDependencyError,
    ext_excs.ExtensionDependencyNotFoundError,
):
    """Raised when an event hook dependency required by the event hook is not found in the event hooks
    service during event hook dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_FOUND_ERROR"


class IncompatibleExtensionDependencyVersionError(
    EventHookDependencyError,
    ext_excs.IncompatibleExtensionDependencyVersionError,
):
    """Raised when an event hook dependency's version is incompatible with the version required
    by the event hook during event hook dependency resolution.
    """

    code = "INCOMPATIBLE_EXTENSION_DEPENDENCY_VERSION_ERROR"


class EventHookDependsOnInvalidExtensionDependencyError(
    EventHookDependencyError,
    ext_excs.ExtensionDependsOnInvalidExtensionDependencyError,
):
    """Raised when an event hook depends on another event hook that itself has invalid dependencies
    during event hook dependency resolution.
    """

    code = "EVENT_HOOK_DEPENDS_ON_INVALID_EXTENSION_DEPENDENCY_ERROR"


class EventHookDependencyCycleError(
    EventHookDependencyError,
    ext_excs.ExtensionDependencyCycleError,
):
    """Raised when an event hook is part of a dependency cycle during event hook
    dependency resolution.
    """

    code = "EVENT_HOOK_DEPENDENCY_CYCLE_ERROR"


class ConflictingEventHookLabelError(
    EventHookDependencyError,
    ext_excs.ConflictingExtensionLabelError,
):
    """Raised during event hook dependency resolution when an event hook's label is also
    used by another event hook in the same load or by one that is already loaded.
    """

    code = "CONFLICTING_EVENT_HOOK_LABEL_ERROR"


class ExtensionDependencyNotRunningError(
    EventHookDependencyError,
    ext_excs.ExtensionDependencyNotRunningError,
):
    """Raised when an event hook dependency required by the event hook is present but not currently
    running during event hook dependency resolution.
    """

    code = "EXTENSION_DEPENDENCY_NOT_RUNNING_ERROR"


class EventHookOperationError(EventHooksServiceError):
    """Base exception for all errors that occur during the operation of a particular
    event hook.
    """

    code = "EVENT_HOOK_OPERATION_ERROR"


class EventHookSetupError(EventHookOperationError):
    """Raised when an event hook fails to set up during event hook operation."""

    code = "EVENT_HOOK_SETUP_ERROR"

    def __init__(
        self,
        event_hook_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to load event hook '{event_hook_str}'. An error occurred "
                f"while the event hook was setting up: {error_message}"
            ),
            detail=detail,
        )


class EventHookTriggerError(EventHookOperationError):
    """Raised when an event hook fails while handling a triggered event during event
    hook operation.
    """

    code = "EVENT_HOOK_TRIGGER_ERROR"

    def __init__(
        self,
        event_hook_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Event hook '{event_hook_str}' failed while handling a triggered "
                f"event: {error_message}"
            ),
            detail=detail,
        )


class EventHookTeardownError(EventHookOperationError):
    """Raised when an event hook fails to tear down during event hook operation."""

    code = "EVENT_HOOK_TEARDOWN_ERROR"

    def __init__(
        self,
        event_hook_str: str,
        error_message: str,
        detail: dict[str, JsonValue] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to unload event hook '{event_hook_str}'. An error occurred "
                f"while the event hook was tearing down: {error_message}"
            ),
            detail=detail,
        )


class EventHookDiscoveryFileSystemError(
    EventHooksServiceError,
    ext_excs.ExtensionDiscoveryFileSystemError,
):
    """Raised when a recursive filesystem scan for event hooks fails at the filesystem level."""

    code = "EVENT_HOOK_DISCOVERY_FILE_SYSTEM_ERROR"
