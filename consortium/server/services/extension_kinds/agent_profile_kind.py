import uuid
from collections.abc import Sequence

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
from consortium.framework.agents.base_agent_type import BaseAgentType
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
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    DuplicateAgentTypeNameError,
    UnresolvableAgentTypeReferenceError,
)
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extension_kinds.extension_kind import (
    ExtensionKind,
    ExtensionLoadingExceptions,
)


class AgentProfileKind(ExtensionKind[BaseAgentTemplate, AgentProfile]):
    manifest_type = "agent"
    entry_point_type = BaseAgentTemplate
    framework_error = (
        AgentTemplatesFrameworkError,
        AgentGeneratorsFrameworkError,
        AgentCapabilitiesFrameworkError,
    )
    # Raise agent profile exceptions directly from the shared loader/registry pipeline
    # instead of raising generic extension exceptions and remapping them downstream.
    exceptions = ExtensionLoadingExceptions(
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

    def get_id(self, loaded: AgentProfile) -> uuid.UUID:
        return loaded.agent_profile_id

    def assemble(self, entry: BaseAgentTemplate) -> AgentProfile:
        # Framework user passes in the agent type class, instantiate the agent type. A
        # `str` is an agent type reference to another profile's agent type and is left
        # alone: it is resolved against the loaded profiles when this profile loads, by
        # `AgentProfileKind.on_register`. Instantiating
        # unconditionally here would call the string itself. The generator derives its agent type and
        # compatible listener types from its creating template, so no class writes here.
        if not isinstance(entry.agent_type, str):
            entry.agent_type = entry.agent_type()
        return AgentProfile(
            agent_generator=entry.agent_generator,
            agent_template=entry,
            agent_type=entry.agent_type,
        )

    # Both checks run before the profile is committed, so a profile whose agent type is
    # refused is never left registered.
    async def on_register(
        self,
        loaded: AgentProfile,
        context: dict,
        registered: Sequence[AgentProfile],
    ) -> AgentProfile:
        if isinstance(loaded.agent_type, str):
            self._resolve_agent_type_reference(
                agent_profile=loaded,
                registered=registered,
            )
        else:
            self._validate_agent_type_name_is_unique(
                agent_profile=loaded,
                registered=registered,
            )
        return loaded

    def _resolve_agent_type_reference(
        self,
        agent_profile: AgentProfile,
        registered: Sequence[AgentProfile],
    ) -> None:
        agent_type_name = agent_profile.agent_type
        # Only the profiles the referencing profile depends on are searched. The
        # dependency is what makes the defining profile load first, and registration has
        # already checked that each dependency is registered.
        dependency_labels = {
            dependency.name for dependency in agent_profile.extension_dependencies
        }
        for registered_profile in registered:
            if (
                registered_profile.label in dependency_labels
                and registered_profile.agent_type.name == agent_type_name
            ):
                # The defining profile's own instance is shared rather than a fresh one
                # built from its class: agent types define no `__eq__`, so every
                # consumer that compares or deduplicates them does it by identity, and a
                # second instance would read as a different agent type carrying the
                # same name. Sharing is safe because `BaseAgentType` keeps its state on
                # the class, not the instance.
                resolved_agent_type: BaseAgentType = registered_profile.agent_type
                # Move the profile and its template off the string together; the
                # generator derives its agent type from the template, so updating the
                # template is enough.
                agent_profile.agent_type = resolved_agent_type
                agent_profile.agent_template.agent_type = resolved_agent_type
                return
        raise UnresolvableAgentTypeReferenceError(
            agent_template_str=str(agent_profile.agent_template),
            agent_type_name=agent_type_name,
        )

    def _validate_agent_type_name_is_unique(
        self,
        agent_profile: AgentProfile,
        registered: Sequence[AgentProfile],
    ) -> None:
        agent_type = agent_profile.agent_type
        for registered_profile in registered:
            registered_agent_type = registered_profile.agent_type
            if (
                registered_agent_type.name == agent_type.name
                and registered_agent_type.__class__ is not agent_type.__class__
            ):
                raise DuplicateAgentTypeNameError(
                    agent_template_str=str(agent_profile.agent_template),
                    conflicting_agent_template_str=str(
                        registered_profile.agent_template
                    ),
                    agent_type_name=agent_type.name,
                )
