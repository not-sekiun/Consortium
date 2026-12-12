import uuid

from consortium.framework._core.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplatesFrameworkError,
)
from consortium.framework._core.framework_exceptions.listeners_framework_exceptions import (
    ListenersFrameworkError,
)
from consortium.framework.listeners.base_listener_template import BaseListenerTemplate
from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    ConflictingListenerProfileLabelError,
    DuplicateListenerProfileLabelError,
    ExtensionDependencyNotFoundError,
    IncompatibleExtensionDependencyVersionError,
    IncompatibleListenerProfileFrameworkVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalListenerProfileError,
    InvalidListenerProfileManifestFileJSONError,
    InvalidListenerProfileManifestFileSchemaError,
    InvalidListenerProfilePyProjectFileDependencyError,
    InvalidListenerProfilePyProjectFileTOMLError,
    ListenerProfileAlreadyRegisteredError,
    ListenerProfileDependencyCycleError,
    ListenerProfileDependsOnInvalidExtensionDependencyError,
    ListenerProfileEntryPointModuleNotFoundError,
    ListenerProfileInterfaceError,
    ListenerProfileManifestFileNotFoundError,
    ListenerProfileNotFoundError,
    ListenerProfileSymbolNotFoundError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.objects.c2_profile_objects import ListenerProfile
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)


class ListenerProfileKind(ExtensionKind[BaseListenerTemplate, ListenerProfile]):
    manifest_type = "listener"
    entry_point_type = BaseListenerTemplate
    framework_error = (
        ListenerTemplatesFrameworkError,
        ListenersFrameworkError,
    )
    # Raise listener profile exceptions directly from the shared loader/registry pipeline
    # instead of raising generic extension exceptions and remapping them downstream.
    exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=ListenerProfileManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidListenerProfileManifestFileJSONError,
        invalid_manifest_file_schema=InvalidListenerProfileManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidListenerProfilePyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidListenerProfilePyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=ListenerProfileEntryPointModuleNotFoundError,
        symbol_not_found=ListenerProfileSymbolNotFoundError,
        interface_error=ListenerProfileInterfaceError,
        internal_error=InternalListenerProfileError,
        incompatible_framework_version=IncompatibleListenerProfileFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=ListenerProfileDependsOnInvalidExtensionDependencyError,
        dependency_cycle=ListenerProfileDependencyCycleError,
        conflicting_label=ConflictingListenerProfileLabelError,
        not_found=ListenerProfileNotFoundError,
        already_registered=ListenerProfileAlreadyRegisteredError,
        duplicate_label=DuplicateListenerProfileLabelError,
    )

    def get_id(self, loaded: ListenerProfile) -> uuid.UUID:
        return loaded.listener_profile_id

    def assemble(self, entry: BaseListenerTemplate) -> ListenerProfile:
        # Framework user passes in the listener type class, instantiate the listener
        # type. The listener derives its listener type from its creating template, so
        # no class writes here.
        entry.listener_type = entry.listener_type()
        return ListenerProfile(
            listener=entry.listener,
            listener_template=entry,
            listener_type=entry.listener_type,
        )
