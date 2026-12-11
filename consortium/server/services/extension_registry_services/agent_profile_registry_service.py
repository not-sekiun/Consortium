import uuid

from consortium.framework.agents.base_agent_type import BaseAgentType
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileLoadingError,
)
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    DuplicateAgentTypeNameError,
    UnresolvableAgentTypeReferenceError,
)
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extension_registry_services.extension_registry_service import (
    ExtensionRegistryService,
)


class AgentProfileRegistryService(
    ExtensionRegistryService[AgentProfile, AgentProfileLoadingError],
):
    def _get_extension_id(self, extension: AgentProfile) -> uuid.UUID:
        return extension.agent_profile_id

    # Both checks run before the profile is committed, so a profile whose agent type is
    # refused is never left registered.
    async def _extension_load_procedure(
        self,
        extension: AgentProfile,
        context: dict,
    ) -> AgentProfile:
        if isinstance(extension.agent_type, str):
            self._resolve_agent_type_reference(agent_profile=extension)
        else:
            self._validate_agent_type_name_is_unique(agent_profile=extension)
        return extension

    def _resolve_agent_type_reference(self, agent_profile: AgentProfile) -> None:
        agent_type_name = agent_profile.agent_type
        # Only the profiles the referencing profile depends on are searched. The
        # dependency is what makes the defining profile load first, and registration has
        # already checked that each dependency is registered.
        dependency_labels = {
            dependency.name for dependency in agent_profile.extension_dependencies
        }
        for registered_profile in self.get_all_extensions():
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

    def _validate_agent_type_name_is_unique(self, agent_profile: AgentProfile) -> None:
        agent_type = agent_profile.agent_type
        for registered_profile in self.get_all_extensions():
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
