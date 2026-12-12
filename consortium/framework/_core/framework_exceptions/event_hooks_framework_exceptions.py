from consortium.framework._core.framework_exceptions.extensions_framework_exceptions import (
    ExtensionsFrameworkError,
)


class EventHooksFrameworkError(
    ExtensionsFrameworkError,
):
    """Base exception for all errors that occur within the event hooks framework."""

    code = "EVENT_HOOKS_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "event hook"
