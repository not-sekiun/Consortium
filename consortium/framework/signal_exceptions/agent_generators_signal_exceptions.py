from consortium.framework.signal_exceptions._runnable_signal_exceptions import (
    RunnableRuntimeError,
    RunnableStartError,
    RunnableStopError,
)


class AgentGeneratorStartError(RunnableStartError):
    """Raise from a start hook to abort starting the agent generator with an error."""


class AgentGeneratorBuildStepRuntimeError(RunnableRuntimeError):
    """Raise from a build step to signal that an error occurred while building the agent."""


class AgentGeneratorStopError(RunnableStopError):
    """Raise from a stop hook to abort stopping the agent generator with an error."""
