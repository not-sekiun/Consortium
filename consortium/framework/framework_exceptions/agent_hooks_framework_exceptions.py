from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)


class AgentHooksFrameworkError(BaseFrameworkError):
    """Base exception for all errors that occur within the agent hooks framework."""

    code = "AGENT_HOOKS_FRAMEWORK_ERROR"


class AgentHookConfigurationError(AgentHooksFrameworkError):
    """Base exception for errors in an agent hook's class-level configuration."""

    code = "AGENT_HOOK_CONFIGURATION_ERROR"


class MissingAgentHookConfigurationParameterError(AgentHookConfigurationError):
    """Raised when a required class attribute is missing on an agent hook."""

    code = "MISSING_AGENT_HOOK_CONFIGURATION_PARAMETER_ERROR"

    def __init__(self, agent_hook_filepath: str, parameter_name: str):
        super().__init__(
            message=(
                f"Failed to configure the agent hook at '{agent_hook_filepath}'. "
                f"The required class attribute '{parameter_name}' was not declared."
            ),
        )


class InvalidAgentHookConfigurationParameterTypeError(AgentHookConfigurationError):
    """Raised when an agent hook class attribute has an invalid type."""

    code = "INVALID_AGENT_HOOK_CONFIGURATION_PARAMETER_TYPE_ERROR"

    def __init__(
        self,
        agent_hook_str: str,
        parameter_name: str,
        parameter_type: str,
    ):
        super().__init__(
            message=(
                f"Failed to configure the agent hook '{agent_hook_str}'. The class "
                f"attribute '{parameter_name}' must be of type '{parameter_type}'."
            ),
        )


class EmptyAgentHookNameError(AgentHookConfigurationError):
    """Raised when an agent hook's `name` attribute is empty."""

    code = "EMPTY_AGENT_HOOK_NAME_ERROR"

    def __init__(self, agent_hook_filepath: str):
        super().__init__(
            message=(
                f"Failed to configure the agent hook at '{agent_hook_filepath}'. Its "
                "`name` attribute cannot be empty."
            ),
        )


class EmptyAgentHookExecutionTriggersError(AgentHookConfigurationError):
    """Raised when an agent hook declares an empty `execution_triggers` set."""

    code = "EMPTY_AGENT_HOOK_EXECUTION_TRIGGERS_ERROR"

    def __init__(self, agent_hook_str: str):
        super().__init__(
            message=(
                f"Failed to configure the agent hook '{agent_hook_str}'. Its "
                "`execution_triggers` set must contain at least one "
                "`AgentLifecycleEvent`."
            ),
        )
