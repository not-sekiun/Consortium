from typing import Any

from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    ExtensionConfigurationError,
    ExtensionsFrameworkError,
)


class ListenerTemplatesFrameworkError(
    ExtensionsFrameworkError,
):
    """Base exception for all errors that occur within the listener templates framework."""

    code = "LISTENER_TEMPLATES_FRAMEWORK_ERROR"

    _EXTENSION_TYPE = "listener template"


class DuplicateListenerTemplateOptionNameError(
    ExtensionConfigurationError, ListenerTemplatesFrameworkError
):
    """Raised when duplicate option names are provided in a listener template's definition
    during listener template configuration.
    """

    code = "DUPLICATE_LISTENER_TEMPLATE_OPTION_NAME_ERROR"

    def __init__(self, listener_template_str: str, option_name: str):
        super().__init__(
            message=(
                f"Failed to configure the listener template {listener_template_str}'. "
                f"The options provided to the listener template must not have "
                f"duplicate names but the name '{option_name}' was duplicated."
            ),
        )


class EmptyListenerTypeNameError(
    ExtensionConfigurationError, ListenerTemplatesFrameworkError
):
    """Raised when a listener template's listener type is empty."""

    code = "EMPTY_LISTENER_TYPE_NAME_ERROR"

    def __init__(self, listener_template_str: str):
        super().__init__(
            message=(
                f"Failed to configure the listener template '{listener_template_str}'. "
                f"Its `listener_type` cannot be empty."
            ),
        )


class ListenerTemplateOptionError(ListenerTemplatesFrameworkError):
    """Base exception for all errors related to listener template options."""

    code = "LISTENER_TEMPLATE_OPTION_ERROR"


class ListenerTemplateValidatingFunctionError(ListenerTemplateOptionError):
    """Raised when a listener template rejects its resolved options."""

    code = "LISTENER_TEMPLATE_VALIDATING_FUNCTION_ERROR"

    def __init__(
        self,
        listener_template_str: str,
        error_message: str,
        detail: dict[str, Any] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to create the listener from the Listener template "
                f"{listener_template_str}. The listener template's validating function "
                f"failed to validate its options. {error_message}"
            ),
            detail=detail,
        )


class ListenerTemplateOptionNotFoundError(ListenerTemplateOptionError):
    """Raised when a provided option name is not found in the listener template when
    attempting to create a listener from the listener template.
    """

    code = "LISTENER_TEMPLATE_OPTION_NOT_FOUND_ERROR"

    def __init__(self, listener_template_str: str, option_name: str):
        super().__init__(
            message=(
                f"Failed to create the listener from the listener template "
                f"'{listener_template_str}'. The provided option '{option_name}' was not "
                f"found in the listener template."
            ),
        )


class ListenerTemplateOptionValueValidationError(ListenerTemplateOptionError):
    """Raised when an invalid value is provided for a listener template option when
    attempting to create a listener from the listener template.
    """

    code = "LISTENER_TEMPLATE_OPTION_VALUE_VALIDATION_ERROR"

    def __init__(
        self,
        listener_template_str: str,
        option_name: str,
        option_value: Any,
        error_message: str,
        detail: dict[str, Any] | None = None,
    ):
        super().__init__(
            message=(
                f"Failed to create the listener from the listener template "
                f"'{listener_template_str}'. The provided value '{option_value}' for "
                f"the option '{option_name}' is invalid. {error_message}"
            ),
            detail={
                "option_str": option_name,
                "option_value": option_value,
                "error_message": error_message,
                "error_detail": detail,
            },
        )


class MissingRequiredListenerTemplateOptionError(
    ListenerTemplateOptionError,
):
    """Raised when a required option is not provided when attempting to create a listener
    from the listener template.
    """

    code = "MISSING_REQUIRED_LISTENER_TEMPLATE_OPTION_ERROR"

    def __init__(self, listener_template_str: str, option_name: str):
        super().__init__(
            message=(
                f"Failed to create the listener from the listener template "
                f"'{listener_template_str}'. The required option '{option_name}' was not "
                f"provided."
            ),
            detail={
                "listener_template_str": listener_template_str,
                "option_str": option_name,
            },
        )
