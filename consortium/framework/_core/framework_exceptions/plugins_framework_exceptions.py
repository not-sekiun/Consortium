from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    EmptyExtensionLabelError,
    ExtensionConfigurationError,
    ExtensionsFrameworkError,
    InvalidExtensionConfigurationParameterTypeError,
    InvalidExtensionDependencyVersionSpecifierError,
    InvalidExtensionLabelError,
    InvalidExtensionVersionError,
    InvalidFrameworkVersionSpecifierError as InvalidExtensionFrameworkVersionSpecifierError,
    MissingExtensionConfigurationParameterError,
    RunnableAlreadyRunningError,
    RunnableFatalError,
    RunnableNotRunningError,
    RunnableOperationError,
    RunnableRuntimeError,
    RunnableStartError,
    RunnableStateError,
    RunnableStopError,
)


class PluginsFrameworkError(
    ExtensionsFrameworkError,
):
    """Base exception for all errors that occur within the plugins framework."""

    code = "PLUGINS_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "plugin"


class PluginConfigurationError(
    ExtensionConfigurationError,
    PluginsFrameworkError,
):
    """Base exception for all errors that occur during the configuration of a particular
    plugin.
    """

    code = "PLUGIN_CONFIGURATION_ERROR"


class InvalidPluginConfigurationParameterTypeError(
    InvalidExtensionConfigurationParameterTypeError,
    PluginConfigurationError,
):
    """Raised when a plugin's configuration parameter is not of the expected type during
    plugin configuration.
    """

    code = "INVALID_PLUGIN_CONFIGURATION_PARAMETER_TYPE_ERROR"


class MissingPluginConfigurationParameterError(
    MissingExtensionConfigurationParameterError,
    PluginConfigurationError,
):
    """Raised when a required parameter is not declared in a plugin's definition during
    plugin configuration.
    """

    code = "MISSING_PLUGIN_CONFIGURATION_PARAMETER_ERROR"


class EmptyPluginLabelError(
    EmptyExtensionLabelError,
    PluginConfigurationError,
):
    """Raised when an empty label is provided in a plugin's definition during plugin
    configuration.
    """

    code = "EMPTY_PLUGIN_LABEL_ERROR"


class InvalidPluginLabelError(
    InvalidExtensionLabelError,
    PluginConfigurationError,
):
    """Raised when the label provided in a plugin's definition is not a valid label
    during plugin configuration.
    """

    code = "INVALID_PLUGIN_LABEL_ERROR"


class InvalidPluginVersionError(
    InvalidExtensionVersionError,
    PluginConfigurationError,
):
    """Raised when the plugin version string provided in the plugin's definition is not a
    valid version string according to PEP 440 during plugin configuration.
    """

    code = "INVALID_PLUGIN_VERSION_ERROR"


class InvalidFrameworkVersionSpecifierError(
    InvalidExtensionFrameworkVersionSpecifierError,
    PluginConfigurationError,
):
    """Raised when the framework version specifier string provided in the plugin's
    definition is not a valid version specifier string as defined in PEP 440 during
    plugin configuration.
    """

    code = "INVALID_FRAMEWORK_VERSION_SPECIFIER_ERROR"


class InvalidPluginDependencyVersionSpecifierError(
    InvalidExtensionDependencyVersionSpecifierError,
    PluginConfigurationError,
):
    """Raised when a plugin dependency version specifier string provided in the plugin's
    definition is not a valid version specifier string as defined in PEP 440 during
    plugin configuration.
    """

    code = "INVALID_PLUGIN_DEPENDENCY_VERSION_SPECIFIER_ERROR"


class PluginOperationError(
    RunnableOperationError,
    PluginsFrameworkError,
):
    """Base exception for all errors that occur during the operation of a particular
    plugin.
    """

    code = "PLUGIN_OPERATION_ERROR"


class PluginStartError(RunnableStartError, PluginOperationError):
    """Raised when a plugin fails to start during plugin operation."""

    code = "PLUGIN_START_ERROR"


class PluginRuntimeError(
    RunnableRuntimeError,
    PluginOperationError,
):
    """Raised when a plugin encounters an unhandled error at runtime during plugin
    operation.
    """

    code = "PLUGIN_RUNTIME_ERROR"


class PluginStopError(RunnableStopError, PluginOperationError):
    """Raised when a plugin fails to stop during plugin operation."""

    code = "PLUGIN_STOP_ERROR"


class PluginFatalError(RunnableFatalError, PluginOperationError):
    """Raised when an unhandled exception escapes one of a plugin's life cycle hooks,
    terminating the plugin fatally during plugin operation.
    """

    code = "PLUGIN_FATAL_ERROR"


class PluginStateError(
    RunnableStateError,
    PluginsFrameworkError,
):
    """Base exception for all errors that occur due to invalid plugin status during
    plugin operation.
    """

    code = "PLUGIN_STATE_ERROR"


class PluginNotRunningError(
    RunnableNotRunningError,
    PluginStateError,
):
    """Raised when an operation is attempted on a plugin that requires the plugin to
    already be running but the plugin is not running.
    """

    code = "PLUGIN_NOT_RUNNING_ERROR"


class PluginAlreadyRunningError(
    RunnableAlreadyRunningError,
    PluginStateError,
):
    """Raised when an operation is attempted on a plugin that requires the plugin to not
    already be started or running but the plugin is already started or running.
    """

    code = "PLUGIN_ALREADY_RUNNING_ERROR"
