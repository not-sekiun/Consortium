import pathlib

from consortium.framework._core.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplatesFrameworkError,
)
from consortium.framework._core.framework_exceptions.listeners_framework_exceptions import (
    ListenersFrameworkError,
)
from consortium.framework.listeners.base_listener_template import BaseListenerTemplate
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionLoadingError,
)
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
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
    ExtensionLoadingExceptions,
)


class ListenerProfileLoaderService(ExtensionLoaderService[BaseListenerTemplate]):
    _extension_type = BaseListenerTemplate  # TODO: Fix type mismatch this only describes the input but not output type
    _extension_framework_error = (
        ListenerTemplatesFrameworkError,
        ListenersFrameworkError,
    )
    _extension_manifest_type = "listener"
    # Raise listener profile exceptions directly from the shared loader/registry pipeline
    # instead of raising generic extension exceptions and remapping them downstream.
    _extension_exceptions = ExtensionLoadingExceptions(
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

    @staticmethod
    def _assemble_extension(
        extension_object: BaseListenerTemplate,
    ) -> ListenerProfile:
        # Framework user passes in the listener type class, instantiate the listener
        # type. The listener derives its listener type from its creating template, so
        # no class writes here.
        extension_object.listener_type = extension_object.listener_type()
        return ListenerProfile(
            listener=extension_object.listener,
            listener_template=extension_object,
            listener_type=extension_object.listener_type,
        )

    # Change the return type to ListenerProfile for IDE type checking
    def get_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> ListenerProfile | None:
        return super().get_extension_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )

    # TODO: The return type does not match same type mismatch issue as above comment
    def get_all_extensions_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> tuple[
        list[ListenerProfile],
        list[pathlib.Path],
        list[tuple[pathlib.Path, ExtensionLoadingError]],
    ]:
        return super().get_all_extensions_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )
