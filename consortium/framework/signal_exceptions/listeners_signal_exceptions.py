from consortium.framework.signal_exceptions._runnable_signal_exceptions import (
    RunnableRuntimeError,
    RunnableStartError,
    RunnableStopError,
)


class ListenerStartError(RunnableStartError):
    """Raise from a start hook to abort starting the listener with an error."""


class ListenerRuntimeError(RunnableRuntimeError):
    """Raise from a runtime hook to signal that an error occurred while the listener ran."""


class ListenerStopError(RunnableStopError):
    """Raise from a stop hook to abort stopping the listener with an error."""
