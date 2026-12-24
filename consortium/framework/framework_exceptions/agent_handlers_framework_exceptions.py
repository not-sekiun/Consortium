from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
    ExtensionsFrameworkError,
)


class AgentHandlersFrameworkError(
    ExtensionsFrameworkError,
):
    """Base exception for all errors that occur within the agent handlers framework."""

    code = "AGENT_HANDLERS_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "agent handler"


class EmptyAgentTypeNameError(ExtensionConfigurationError, AgentHandlersFrameworkError):
    """Raised when an agent handler's agent type is empty."""

    code = "EMPTY_AGENT_TYPE_NAME_ERROR"

    def __init__(self, agent_handler_str: str):
        super().__init__(
            message=(
                f"Failed to configure the agent handler '{agent_handler_str}'. Its "
                f"`agent_type` cannot be empty."
            ),
        )


class DuplicateAgentCapabilityNameError(
    ExtensionConfigurationError, AgentHandlersFrameworkError
):
    """Raised when two of an agent handler's capabilities have the same name."""

    code = "DUPLICATE_AGENT_CAPABILITY_NAME_ERROR"

    def __init__(self, agent_handler_str: str, agent_capability_name: str):
        super().__init__(
            message=(
                f"Failed to configure the agent handler '{agent_handler_str}'. Its "
                f"`capabilities` must not have duplicate names but the name "
                f"'{agent_capability_name}' was duplicated."
            ),
        )
