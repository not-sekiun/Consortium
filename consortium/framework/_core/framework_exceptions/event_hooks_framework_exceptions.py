from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    EmptyExtensionLabelError,
    ExtensionConfigurationError,
    ExtensionsFrameworkError,
    InvalidExtensionConfigurationParameterTypeError,
    InvalidExtensionDependencyVersionSpecifierError,
    InvalidExtensionLabelError,
    InvalidExtensionVersionError,
    InvalidFrameworkVersionSpecifierError,
    MissingExtensionConfigurationParameterError,
)


class EventHooksFrameworkError(
    ExtensionsFrameworkError,
):
    """Base exception for all errors that occur within the event hooks framework."""

    code = "EVENT_HOOKS_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "event hook"


class EventHookConfigurationError(
    ExtensionConfigurationError,
    EventHooksFrameworkError,
):
    """Base exception for all errors that occur during the configuration of a particular
    event hook.
    """

    code = "EVENT_HOOK_CONFIGURATION_ERROR"


class InvalidEventHookConfigurationParameterTypeError(
    InvalidExtensionConfigurationParameterTypeError,
    EventHookConfigurationError,
):
    """Raised when an event hook's configuration parameter is not of the expected type during
    event hook configuration.
    """

    code = "INVALID_EVENT_HOOK_CONFIGURATION_PARAMETER_TYPE_ERROR"


class MissingEventHookConfigurationParameterError(
    MissingExtensionConfigurationParameterError,
    EventHookConfigurationError,
):
    """Raised when a required parameter is not declared in an event hook's definition during
    event hook configuration.
    """

    code = "MISSING_EVENT_HOOK_CONFIGURATION_PARAMETER_ERROR"


class EmptyEventHookLabelError(
    EmptyExtensionLabelError,
    EventHookConfigurationError,
):
    """Raised when an empty label is provided in an event hook's definition during event
    hook configuration.
    """

    code = "EMPTY_EVENT_HOOK_LABEL_ERROR"


class InvalidEventHookLabelError(
    InvalidExtensionLabelError,
    EventHookConfigurationError,
):
    """Raised when the label provided in an event hook's definition is not a valid label
    during event hook configuration.
    """

    code = "INVALID_EVENT_HOOK_LABEL_ERROR"


class InvalidEventHookVersionError(
    InvalidExtensionVersionError,
    EventHookConfigurationError,
):
    """Raised when the event hook version string provided in the event hook's definition
    is not a valid version string according to PEP 440 during event hook configuration.
    """

    code = "INVALID_EVENT_HOOK_VERSION_ERROR"


class InvalidFrameworkVersionSpecifierError(
    InvalidFrameworkVersionSpecifierError,
    EventHookConfigurationError,
):
    """Raised when the framework version specifier string provided in the event hook's
    definition is not a valid version specifier string as defined in PEP 440 during
    event hook configuration.
    """

    code = "INVALID_FRAMEWORK_VERSION_SPECIFIER_ERROR"


class InvalidEventHookDependencyVersionSpecifierError(
    InvalidExtensionDependencyVersionSpecifierError,
    EventHookConfigurationError,
):
    """Raised when an event hook dependency version specifier string provided in the event hook's
    definition is not a valid version specifier string as defined in PEP 440 during
    event hook configuration.
    """

    code = "INVALID_EVENT_HOOK_DEPENDENCY_VERSION_SPECIFIER_ERROR"
