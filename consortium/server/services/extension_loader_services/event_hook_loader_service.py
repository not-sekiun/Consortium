from consortium.framework._core.framework_exceptions.event_hooks_framework_exceptions import (
    EventHooksFrameworkError,
)
from consortium.framework.event_hooks.base_event_hook import BaseEventHook
from consortium.server.exceptions.service_exceptions.event_hooks_service_exceptions import (
    ConflictingEventHookLabelError,
    DuplicateEventHookLabelError,
    EventHookAlreadyRegisteredError,
    EventHookDependencyCycleError,
    EventHookDependsOnInvalidExtensionDependencyError,
    EventHookEntryPointModuleNotFoundError,
    EventHookInterfaceError,
    EventHookManifestFileNotFoundError,
    EventHookNotFoundError,
    EventHookSymbolNotFoundError,
    ExtensionDependencyNotFoundError,
    IncompatibleEventHookFrameworkVersionError,
    IncompatibleExtensionDependencyVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalEventHookError,
    InvalidEventHookManifestFileJSONError,
    InvalidEventHookManifestFileSchemaError,
    InvalidEventHookPyProjectFileDependencyError,
    InvalidEventHookPyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
    ExtensionLoadingExceptions,
)


class EventHookLoaderService(ExtensionLoaderService[BaseEventHook]):
    _extension_type = BaseEventHook
    _extension_framework_error = EventHooksFrameworkError
    _extension_manifest_type = "event-hook"
    # Raise event hook exceptions directly from the shared loader/registry pipeline instead
    # of raising generic extension exceptions and remapping them downstream.
    _extension_exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=EventHookManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidEventHookManifestFileJSONError,
        invalid_manifest_file_schema=InvalidEventHookManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidEventHookPyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidEventHookPyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=EventHookEntryPointModuleNotFoundError,
        symbol_not_found=EventHookSymbolNotFoundError,
        interface_error=EventHookInterfaceError,
        internal_error=InternalEventHookError,
        incompatible_framework_version=IncompatibleEventHookFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=EventHookDependsOnInvalidExtensionDependencyError,
        dependency_cycle=EventHookDependencyCycleError,
        conflicting_label=ConflictingEventHookLabelError,
        not_found=EventHookNotFoundError,
        already_registered=EventHookAlreadyRegisteredError,
        duplicate_label=DuplicateEventHookLabelError,
    )
