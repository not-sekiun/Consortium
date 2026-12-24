import uuid
from collections.abc import Sequence

from consortium.framework.agents.base_agent_capability import BaseAgentCapability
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
    ConflictingAgentCapabilityNameError,
    DuplicateAgentTypeNameError,
    InvalidCapabilityReferenceTargetError,
    ReferencedAgentCapabilityNotFoundError,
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
    # that name alone. A handler without one runs no agents, so any number can load.
    async def on_register(
        self,
        loaded: BaseAgentHandler,
        context: dict,
        registered: Sequence[BaseAgentHandler],
    ) -> BaseAgentHandler:
        for registered_handler in registered:
            if (
                loaded.agent_type is not None
                and registered_handler.agent_type == loaded.agent_type
            ):
                raise DuplicateAgentTypeNameError(
                    agent_handler_str=str(loaded),
                    conflicting_agent_handler_str=str(registered_handler),
                    agent_type=loaded.agent_type,
                )
        if loaded.capability_references:
            loaded.capabilities = self._resolve_capabilities(
                loaded=loaded, registered=registered
            )
        return loaded

    # The handler's own capabilities and those it references. The handlers it references
    # are its dependencies, so they are registered, with their own references resolved.
    @staticmethod
    def _resolve_capabilities(
        loaded: BaseAgentHandler,
        registered: Sequence[BaseAgentHandler],
    ) -> dict[str, type[BaseAgentCapability]]:
        registered_label_handler_map = {
            registered_handler.label: registered_handler
            for registered_handler in registered
        }
        # Read from the class: an instance that is loaded again after an unload still has
        # the capabilities resolved the last time.
        capabilities = dict(type(loaded).capabilities)
        sources = dict.fromkeys(capabilities, loaded)
        for reference in loaded.capability_references:
            referenced_handler = registered_label_handler_map.get(
                reference.handler_label
            )
            if referenced_handler is None:
                raise InvalidCapabilityReferenceTargetError(
                    agent_handler_str=str(loaded),
                    referenced_label=reference.handler_label,
                )
            available_names = referenced_handler.capabilities.keys()
            named = reference.include or reference.exclude or frozenset()
            if missing_names := named - available_names:
                raise ReferencedAgentCapabilityNotFoundError(
                    agent_handler_str=str(loaded),
                    referenced_handler_str=str(referenced_handler),
                    agent_capability_names=sorted(missing_names),
                )
            for name in reference.include or available_names - named:
                capability = referenced_handler.capabilities[name]
                # The same class can come from two handlers that both reuse it from a
                # third. That is one capability, not a conflict.
                if capabilities.setdefault(name, capability) is not capability:
                    raise ConflictingAgentCapabilityNameError(
                        agent_handler_str=str(loaded),
                        agent_capability_name=name,
                        source_handler_str=str(sources[name]),
                        conflicting_source_handler_str=str(referenced_handler),
                    )
                sources.setdefault(name, referenced_handler)
        return capabilities
