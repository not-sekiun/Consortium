import pathlib

from consortium.framework._core.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilitiesFrameworkError,
)
from consortium.framework._core.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorsFrameworkError,
)
from consortium.framework._core.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplatesFrameworkError,
)
from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileAlreadyRegisteredError,
    AgentProfileDependencyCycleError,
    AgentProfileDependsOnInvalidExtensionDependencyError,
    AgentProfileEntryPointModuleNotFoundError,
    AgentProfileInterfaceError,
    AgentProfileManifestFileNotFoundError,
    AgentProfileNotFoundError,
    AgentProfileSymbolNotFoundError,
    ConflictingAgentProfileLabelError,
    DuplicateAgentProfileLabelError,
    ExtensionDependencyNotFoundError,
    IncompatibleAgentProfileFrameworkVersionError,
    IncompatibleExtensionDependencyVersionError,
    IncompatibleThirdPartyDependencyVersionError,
    InternalAgentProfileError,
    InvalidAgentProfileManifestFileJSONError,
    InvalidAgentProfileManifestFileSchemaError,
    InvalidAgentProfilePyProjectFileDependencyError,
    InvalidAgentProfilePyProjectFileTOMLError,
    ThirdPartyDependencyNotFoundError,
)
from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionLoadingError,
)
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extension_loader_services.extension_loader_service import (
    ExtensionLoaderService,
    ExtensionLoadingExceptions,
)


class AgentProfileLoaderService(ExtensionLoaderService[BaseAgentTemplate]):
    _extension_type = BaseAgentTemplate  # TODO: Fix type mismatch this only describes the input but not output type
    _extension_framework_error = (
        AgentTemplatesFrameworkError,
        AgentGeneratorsFrameworkError,
        AgentCapabilitiesFrameworkError,
    )
    _extension_manifest_type = "agent"
    # Raise agent profile exceptions directly from the shared loader/registry pipeline
    # instead of raising generic extension exceptions and remapping them downstream.
    _extension_exceptions = ExtensionLoadingExceptions(
        manifest_file_not_found=AgentProfileManifestFileNotFoundError,
        invalid_manifest_file_json=InvalidAgentProfileManifestFileJSONError,
        invalid_manifest_file_schema=InvalidAgentProfileManifestFileSchemaError,
        invalid_pyproject_file_toml=InvalidAgentProfilePyProjectFileTOMLError,
        invalid_pyproject_file_dependency=InvalidAgentProfilePyProjectFileDependencyError,
        third_party_dependency_not_found=ThirdPartyDependencyNotFoundError,
        incompatible_third_party_dependency_version=IncompatibleThirdPartyDependencyVersionError,
        entry_point_module_not_found=AgentProfileEntryPointModuleNotFoundError,
        symbol_not_found=AgentProfileSymbolNotFoundError,
        interface_error=AgentProfileInterfaceError,
        internal_error=InternalAgentProfileError,
        incompatible_framework_version=IncompatibleAgentProfileFrameworkVersionError,
        extension_dependency_not_found=ExtensionDependencyNotFoundError,
        incompatible_extension_dependency_version=IncompatibleExtensionDependencyVersionError,
        depends_on_invalid_extension_dependency=AgentProfileDependsOnInvalidExtensionDependencyError,
        dependency_cycle=AgentProfileDependencyCycleError,
        conflicting_label=ConflictingAgentProfileLabelError,
        not_found=AgentProfileNotFoundError,
        already_registered=AgentProfileAlreadyRegisteredError,
        duplicate_label=DuplicateAgentProfileLabelError,
    )

    @staticmethod
    def _assemble_extension(
        extension_object: BaseAgentTemplate,
    ) -> AgentProfile:
        # Framework user passes in the agent type class, instantiate the agent type. A
        # `str` is an agent type reference to another profile's agent type and is left
        # alone: it is resolved against the loaded profiles when this profile loads, by
        # `AgentProfileRegistryService._extension_load_procedure`. Instantiating
        # unconditionally here would call the string itself. The generator derives its agent type and
        # compatible listener types from its creating template, so no class writes here.
        if not isinstance(extension_object.agent_type, str):
            extension_object.agent_type = extension_object.agent_type()
        return AgentProfile(
            agent_generator=extension_object.agent_generator,
            agent_template=extension_object,
            agent_type=extension_object.agent_type,
        )

    # Change the return type to AgentProfile for IDE type checking
    def get_extension_from_directory(
        self,
        directory: pathlib.Path,
        ignore_enabled_extension_flag: bool = False,
    ) -> AgentProfile | None:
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
        list[AgentProfile],
        list[pathlib.Path],
        list[tuple[pathlib.Path, ExtensionLoadingError]],
    ]:
        return super().get_all_extensions_from_directory(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )
