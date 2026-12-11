from consortium.framework.signal_exceptions._runnable_signal_exceptions import (
    RunnableRuntimeError,
    RunnableStartError,
    RunnableStopError,
)
from consortium.framework.signal_exceptions.base_signal_exception import (
    BaseSignalException,
)


class PluginSetupError(BaseSignalException):
    """Raise from `on_setup` to abort loading the plugin with an error."""


class PluginTeardownError(BaseSignalException):
    """Raise from `on_teardown` to abort unloading the plugin with an error."""


class PluginStartError(RunnableStartError):
    """Raise from a start hook to abort starting the plugin with an error."""


class PluginRuntimeError(RunnableRuntimeError):
    """Raise from a runtime hook to signal that an error occurred while the plugin ran."""


class PluginStopError(RunnableStopError):
    """Raise from a stop hook to abort stopping the plugin with an error."""
