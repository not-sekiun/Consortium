from pydantic import JsonValue

from consortium.framework._core.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)


class ExtensionsFrameworkError(BaseFrameworkError):
    """Base exception for all errors that occur within the extensions framework."""

    code = "EXTENSIONS_FRAMEWORK_ERROR"

    # Set by each extension kind (plugin, listener, ...). Errors raised for no particular
    # kind fall back to _GENERIC_TYPE.
    _EXTENSION_TYPE: str | None = None
    _GENERIC_TYPE = "extension"
    _MESSAGE_TEMPLATE = ""  # Holds the pure template string
    # Holds the template string that has the $C_LOWER$ and $C_CAPITAL$ replaced by the
    # particular extension type.
    _MESSAGE = ""

    def __init__(
        self,
        message: str | None = None,
        detail: dict[str, JsonValue] | None = None,
        **kwargs,
    ):
        if message:
            super().__init__(message=message, detail=detail)
        else:
            super().__init__(message=self._MESSAGE.format(**kwargs), detail=detail)

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        extension_type = cls._EXTENSION_TYPE or cls._GENERIC_TYPE
        extension_lower = extension_type.lower()
        extension_capital = extension_type.capitalize()
        cls._MESSAGE = cls._MESSAGE_TEMPLATE.replace(
            "$C_LOWER$",
            extension_lower,
        ).replace(
            "$C_CAPITAL$",
            extension_capital,
        )


class ExtensionConfigurationError(ExtensionsFrameworkError):
    """Base exception for all errors that occur during the configuration of a particular
    extension.
    """

    code = "EXTENSION_CONFIGURATION_ERROR"


class InvalidExtensionConfigurationParameterTypeError(ExtensionConfigurationError):
    """Raised when an extension's configuration parameter is not of the expected type during
    extension configuration.
    """

    code = "INVALID_EXTENSION_CONFIGURATION_PARAMETER_TYPE_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ {extension_str}. The parameter "
        "`{parameter_name}` must be of type `{parameter_type}` in the $C_LOWER$'s "
        "definition. Modify the $C_LOWER$'s `{parameter_name}` class variable to be of "
        "the proper type."
    )

    def __init__(
        self,
        extension_str: str,
        parameter_name: str,
        parameter_type: str,
    ):
        super().__init__(
            extension_str=extension_str,
            parameter_name=parameter_name,
            parameter_type=parameter_type,
        )


class MissingExtensionConfigurationParameterError(ExtensionConfigurationError):
    """Raised when a required parameter is not declared in an extension's definition during
    extension configuration.
    """

    code = "MISSING_EXTENSION_CONFIGURATION_PARAMETER_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ {extension_str}. The parameter "
        "`{parameter_name}` was not declared in the $C_LOWER$'s definition. Modify the "
        "$C_LOWER$ to include `{parameter_name}` as a class variable of the proper "
        "type."
    )

    def __init__(self, extension_str: str, parameter_name: str):
        super().__init__(
            extension_str=extension_str,
            parameter_name=parameter_name,
        )


class EmptyExtensionLabelError(ExtensionConfigurationError):
    """Raised when an empty label is provided in an extension's definition during extension
    configuration.
    """

    code = "EMPTY_EXTENSION_LABEL_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ defined at '{extension_filepath}'. The "
        "label provided in the $C_LOWER$'s definition during configuration cannot be "
        "an empty string. Redeclare the $C_LOWER$'s `label` class attribute to be a "
        "unique non-empty string."
    )

    def __init__(self, extension_filepath: str):
        super().__init__(extension_filepath=extension_filepath)


class InvalidExtensionLabelError(ExtensionConfigurationError):
    """Raised when the label provided in an extension's definition is not a valid label
    during extension configuration.
    """

    code = "INVALID_EXTENSION_LABEL_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ defined at '{extension_filepath}'. The "
        "label '{label}' provided in the $C_LOWER$'s definition is not valid. A label "
        "may contain only ASCII letters, digits, '.', '_' and '-', and must start and "
        "end with a letter or digit, for example 'consortium.plugins.agent_report'."
    )

    def __init__(self, extension_filepath: str, label: str):
        super().__init__(extension_filepath=extension_filepath, label=label)


class InvalidExtensionVersionError(ExtensionConfigurationError):
    """Raised when the extension version string provided in the extension's definition is not a
    valid version string according to PEP 440 during extension configuration.
    """

    code = "INVALID_EXTENSION_VERSION_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ {extension_str}. The $C_LOWER$ version "
        "string provided '{version}' is not a valid versioning string. See PEP"
        " 440 for more details on valid versioning strings."
    )

    def __init__(self, extension_str: str, version: str):
        super().__init__(extension_str=extension_str, version=version)


class InvalidFrameworkVersionSpecifierError(ExtensionConfigurationError):
    """Raised when the framework version specifier string provided in the extension's
    definition is not a valid version specifier string as defined in PEP 440 during
    extension configuration.
    """

    code = "INVALID_FRAMEWORK_VERSION_SPECIFIER_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ {extension_str}. The framework version "
        "specifier string provided '{framework_version_specifier}' is not a "
        "valid version specifier string. See PEP 440 for details on version "
        "specifier strings."
    )

    def __init__(self, extension_str: str, framework_version_specifier: str):
        super().__init__(
            extension_str=extension_str,
            framework_version_specifier=framework_version_specifier,
        )


class InvalidExtensionDependencyVersionSpecifierError(ExtensionConfigurationError):
    """Raised when an entry of the extension's `extension_dependencies` is not an extension
    label with an optional PEP 440 version specifier during extension configuration. Extras,
    environment markers and URLs are not allowed.
    """

    code = "INVALID_EXTENSION_DEPENDENCY_VERSION_SPECIFIER_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to configure the $C_LOWER$ {extension_str}. The extension's "
        "`extension_dependencies` configuration parameter contains the invalid "
        "dependency entry '{invalid_dependency_entry}'. Each entry must be the label "
        "of an extension, optionally followed by a PEP 440 version specifier, for "
        "example 'consortium.plugins.persistence_plugin>=0.1.0'. Extras, environment "
        "markers and URLs are not allowed."
    )

    def __init__(
        self,
        extension_str: str,
        invalid_dependency_entry: str,
    ):
        super().__init__(
            extension_str=extension_str,
            invalid_dependency_entry=invalid_dependency_entry,
        )


class ComponentOperationError(ExtensionsFrameworkError):
    """Base exception for all errors that occur during the operation of a particular
    component.
    """

    code = "COMPONENT_OPERATION_ERROR"

    # The lifecycle also runs things that are not extensions (a listener, an agent
    # generator), so its generic errors keep the word "component".
    _GENERIC_TYPE = "component"


class ComponentStartError(ComponentOperationError):
    """Raised when a component fails to start during component operation."""

    code = "COMPONENT_START_ERROR"

    _MESSAGE_TEMPLATE = "Failed to start the $C_LOWER$ {component_str}. {error_message}"

    def __init__(
        self,
        component_str: str,
        error_message: str,
        detail: dict[str, JsonValue],
    ):
        super().__init__(
            component_str=component_str,
            error_message=error_message,
            detail=detail,
        )


class ComponentRuntimeError(ComponentOperationError):
    """Raised when a component encounters an unhandled error at runtime during component
    operation.
    """

    code = "COMPONENT_RUNTIME_ERROR"

    _MESSAGE_TEMPLATE = "Failed to run the $C_LOWER$ {component_str}. {error_message}"

    def __init__(
        self,
        component_str: str,
        error_message: str,
        detail: dict[str, JsonValue],
    ):
        super().__init__(
            detail=detail,
            component_str=component_str,
            error_message=error_message,
        )


class ComponentStopError(ComponentOperationError):
    """Raised when a component fails to stop during component operation."""

    code = "COMPONENT_STOP_ERROR"

    _MESSAGE_TEMPLATE = "Failed to stop the $C_LOWER$ {component_str}. {error_message}"

    def __init__(
        self,
        component_str: str,
        error_message: str,
        detail: dict[str, JsonValue],
    ):
        super().__init__(
            detail=detail,
            component_str=component_str,
            error_message=error_message,
        )


class ComponentFatalError(ComponentOperationError):
    """Raised when an unhandled exception escapes one of a component's life cycle hooks,
    terminating the component fatally during component operation.
    """

    code = "COMPONENT_FATAL_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to {operation} the $C_LOWER$ {component_str}. An unhandled exception "
        "was raised. {elaboration}"
    )

    def __init__(
        self,
        component_str: str,
        operation: str,
        phase: str,
        underlying_exception: Exception,
    ):
        # The secondary failure raised by the component's own `on_fatal` handler, when it
        # has one. It cannot be chained onto `__cause__`: the life cycle raises this error
        # `from` the underlying exception so the traceback that actually killed the
        # component survives server side, which would overwrite anything chained there.
        self.fatal_hook_error: Exception | None = None

        error_type = type(underlying_exception).__name__
        error_message = str(underlying_exception)
        super().__init__(
            component_str=component_str,
            operation=operation,
            # Rendered the way Python renders an exception on the final line of a
            # traceback. An exception carrying no message renders as its type alone,
            # since a trailing "TypeError: " reads as truncated output.
            elaboration=(
                f"{error_type}: {error_message}" if error_message else error_type
            ),
            # `detail` is serialized to clients through `Status.to_json()`, so it carries
            # only what a client can act on. The traceback stays on `__cause__`, which
            # never crosses the API boundary.
            detail={
                "type": error_type,
                "message": error_message,
                "phase": phase,
            },
        )


class ComponentStateError(ExtensionsFrameworkError):
    """Base exception for all errors that occur due to invalid component status during
    component operation.
    """

    code = "COMPONENT_STATE_ERROR"

    _GENERIC_TYPE = "component"


class ComponentNotRunningError(ComponentStateError):
    """Raised when an operation is attempted on a component that requires the component to
    already be running but the component is not running.
    """

    code = "COMPONENT_NOT_RUNNING_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to perform the requested operation on the $C_LOWER$ {component_str}. "
        "The $C_LOWER$ is not running which conflicts with the operation that was "
        "requested."
    )

    def __init__(
        self,
        component_str: str,
    ):
        super().__init__(component_str=component_str)


class ComponentAlreadyRunningError(ComponentStateError):
    """Raised when an operation is attempted on a component that requires the component to not
    already be started or running but the component is already started or running.
    """

    code = "COMPONENT_ALREADY_RUNNING_ERROR"

    _MESSAGE_TEMPLATE = (
        "Failed to perform the requested operation on the $C_LOWER$ {component_str}. "
        "The $C_LOWER$ is already running which conflicts with the operation that was "
        "requested."
    )

    def __init__(
        self,
        component_str: str,
    ):
        super().__init__(component_str=component_str)
