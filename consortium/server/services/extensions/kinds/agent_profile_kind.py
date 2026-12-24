import uuid
from collections.abc import Sequence

from consortium.framework.agents.base_agent_template import BaseAgentTemplate
from consortium.framework.framework_exceptions.agent_generators_framework_exceptions import (
    AgentGeneratorsFrameworkError,
)
from consortium.framework.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplatesFrameworkError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions import (
    UndeclaredAgentHandlerError,
)
from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileNotFoundError,
)
from consortium.server.objects.c2_profile_objects import AgentProfile
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)


class AgentProfileKind(ExtensionKind[BaseAgentTemplate, AgentProfile]):
    manifest_type = "agent"
    entry_point_type = BaseAgentTemplate
    framework_error = (
        AgentTemplatesFrameworkError,
        AgentGeneratorsFrameworkError,
        # `ExtensionConfigurationError` is every kind's metadata error (a bad label, version,
        # ...), which no kind-specific base covers.
        ExtensionConfigurationError,
    )
    # What the registry raises when no extension of this kind has the ID asked for.
    not_found = AgentProfileNotFoundError

    def __init__(
        self,
        extension_registry: ExtensionRegistry,
        agent_handler_kind: AgentHandlerKind,
    ) -> None:
        self._extension_registry = extension_registry
        self._agent_handler_kind = agent_handler_kind

    def get_id(self, loaded: AgentProfile) -> uuid.UUID:
        return loaded.agent_profile_id

    def get_entry(self, loaded: AgentProfile) -> BaseAgentTemplate:
        return loaded.agent_template

    def assemble(self, entry: BaseAgentTemplate) -> AgentProfile:
        return AgentProfile(
            agent_generator=entry.agent_generator,
            agent_template=entry,
            agent_type=entry.agent_type,
        )

    # A template must depend on the handler of its agent type, not only name the type:
    # the dependency makes the handler load first, and keeps it loaded for as long as
    # agents can be built from the template.
    async def on_register(
        self,
        loaded: AgentProfile,
        context: dict,
        registered: Sequence[AgentProfile],
    ) -> AgentProfile:
        dependency_labels = {
            dependency.name for dependency in loaded.extension_dependencies
        }
        for agent_handler in self._extension_registry.get_extensions(
            self._agent_handler_kind
        ):
            if (
                agent_handler.agent_type == loaded.agent_type
                and agent_handler.label in dependency_labels
            ):
                return loaded
        raise UndeclaredAgentHandlerError(
            agent_template_str=str(loaded.agent_template),
            agent_type=loaded.agent_type,
        )
