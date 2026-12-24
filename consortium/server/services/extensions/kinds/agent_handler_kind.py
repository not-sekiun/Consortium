import uuid
from collections.abc import Sequence

from consortium.framework.agents.base_agent_handler import BaseAgentHandler
from consortium.framework.framework_exceptions.agent_capabilities_framework_exceptions import (
    AgentCapabilitiesFrameworkError,
)
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    AgentHandlersFrameworkError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
)
from consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
    DuplicateAgentTypeNameError,
)
from consortium.server.services.extensions.kinds.extension_kind import (
    ExtensionKind,
)


class AgentHandlerKind(ExtensionKind[BaseAgentHandler, BaseAgentHandler]):
    manifest_type = "agent-handler"
    entry_point_type = BaseAgentHandler
    framework_error = (
        AgentHandlersFrameworkError,
        AgentCapabilitiesFrameworkError,
        # `ExtensionConfigurationError` is every kind's metadata error (a bad label, version,
        # ...), which no kind-specific base covers.
        ExtensionConfigurationError,
    )
    # What the registry raises when no extension of this kind has the ID asked for.
    not_found = AgentHandlerNotFoundError

    def get_id(self, loaded: BaseAgentHandler) -> uuid.UUID:
        return loaded.agent_handler_id

    def assemble(self, entry: BaseAgentHandler) -> BaseAgentHandler:
        return entry

    # An agent type names exactly one handler, so agents and templates can refer to it by
    # that name alone.
    async def on_register(
        self,
        loaded: BaseAgentHandler,
        context: dict,
        registered: Sequence[BaseAgentHandler],
    ) -> BaseAgentHandler:
        for registered_handler in registered:
            if registered_handler.agent_type == loaded.agent_type:
                raise DuplicateAgentTypeNameError(
                    agent_handler_str=str(loaded),
                    conflicting_agent_handler_str=str(registered_handler),
                    agent_type=loaded.agent_type,
                )
        return loaded
