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
    """Raised when two capability classes declared directly on a handler share a name."""

    code = "DUPLICATE_AGENT_CAPABILITY_NAME_ERROR"

    def __init__(self, agent_handler_str: str, agent_capability_name: str):
        super().__init__(
            message=(
                f"Failed to configure the agent handler '{agent_handler_str}'. Its "
                f"`capabilities` must not have duplicate names but the name "
                f"'{agent_capability_name}' was duplicated."
            ),
        )


class DuplicateAgentHookNameError(
    ExtensionConfigurationError, AgentHandlersFrameworkError
):
    """Raised when two hook classes declared on a handler share a name."""

    code = "DUPLICATE_AGENT_HOOK_NAME_ERROR"

    def __init__(self, agent_handler_str: str, agent_hook_name: str):
        super().__init__(
            message=(
                f"Failed to configure the agent handler '{agent_handler_str}'. Its "
                f"`hooks` must not have duplicate names but the name "
                f"'{agent_hook_name}' was duplicated."
            ),
        )


class InvalidCapabilityReferenceError(
    ExtensionConfigurationError, AgentHandlersFrameworkError
):
    """Raised when a capability reference is created with an invalid argument."""

    code = "INVALID_CAPABILITY_REFERENCE_ERROR"

    def __init__(self, handler_label: str, reason: str):
        super().__init__(
            message=(
                f"Failed to create a capability reference to the agent handler "
                f"'{handler_label}'. {reason}"
            ),
        )


class UndeclaredCapabilityReferenceDependencyError(
    ExtensionConfigurationError, AgentHandlersFrameworkError
):
    """Raised when an agent handler's `extension_dependencies` do not include a handler
    that its capabilities reference.
    """

    code = "UNDECLARED_CAPABILITY_REFERENCE_DEPENDENCY_ERROR"

    def __init__(self, agent_handler_str: str, referenced_handler_label: str):
        super().__init__(
            message=(
                f"Failed to configure the agent handler '{agent_handler_str}'. Its "
                f"`capabilities` reference the agent handler "
                f"'{referenced_handler_label}', which is not in its "
                f"`extension_dependencies`. Add the label to `extension_dependencies`."
            ),
        )
