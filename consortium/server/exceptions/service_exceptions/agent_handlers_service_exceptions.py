"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AgentHandlersServiceError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.AgentHandlersServiceError]
        - [`AgentHandlerNotFoundError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.AgentHandlerNotFoundError]
        - [`DuplicateAgentTypeNameError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.DuplicateAgentTypeNameError]
        - [`UndeclaredAgentHandlerError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.UndeclaredAgentHandlerError]
        - [`InvalidCapabilityReferenceTargetError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.InvalidCapabilityReferenceTargetError]
        - [`ReferencedAgentCapabilityNotFoundError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.ReferencedAgentCapabilityNotFoundError]
        - [`ConflictingAgentCapabilityNameError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.ConflictingAgentCapabilityNameError]

Invalid manifests, missing dependencies and duplicate labels raise the generic errors
of `extensions_service_exceptions`. Duplicate agent types and errors resolving capability
references raise the handler errors listed above.
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AgentHandlersServiceError(BaseServiceError):
    """Base exception for all errors that occur within the agent handlers service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "AGENT_HANDLERS_SERVICE_ERROR"


class AgentHandlerNotFoundError(
    AgentHandlersServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when no loaded agent handler has the requested agent type or ID."""

    code = "AGENT_HANDLER_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "agent handler"
    # Handlers are looked up by the agent type they own, so the identifier in the message
    # is usually that and not an ID.
    _MESSAGE_TEMPLATE = (
        "Failed to find the requested $EXTENSION_TYPE$. No $EXTENSION_TYPE$ was found "
        "with the provided agent type or $EXTENSION_TYPE$ ID '{extension_id}'."
    )


class DuplicateAgentTypeNameError(AgentHandlersServiceError):
    """Raised when an agent handler owns the same agent type as one already loaded."""

    code = "DUPLICATE_AGENT_TYPE_NAME_ERROR"

    def __init__(
        self,
        agent_handler_str: str,
        conflicting_agent_handler_str: str,
        agent_type: str,
    ):
        super().__init__(
            message=(
                f"Failed to load agent handler {agent_handler_str}. Its agent type "
                f"'{agent_type}' is already owned by agent handler "
                f"{conflicting_agent_handler_str}. Give each agent handler its own "
                f"agent type."
            ),
        )


class UndeclaredAgentHandlerError(AgentHandlersServiceError):
    """Raised when an agent template's `extension_dependencies` do not include the agent
    handler that owns its agent type.
    """

    code = "UNDECLARED_AGENT_HANDLER_ERROR"

    def __init__(self, agent_template_str: str, agent_type: str):
        super().__init__(
            message=(
                f"Failed to load agent template {agent_template_str}. None of its "
                f"`extension_dependencies` is an agent handler that owns its agent type "
                f"'{agent_type}'. Add the label of the agent handler that owns it to "
                f"`extension_dependencies`."
            ),
        )


class InvalidCapabilityReferenceTargetError(AgentHandlersServiceError):
    """Raised when an agent handler references the capabilities of an extension that is
    not an agent handler.
    """

    code = "INVALID_CAPABILITY_REFERENCE_TARGET_ERROR"

    def __init__(self, agent_handler_str: str, referenced_label: str):
        super().__init__(
            message=(
                f"Failed to load agent handler {agent_handler_str}. Its `capabilities` "
                f"reference the extension '{referenced_label}', which is not an agent "
                f"handler."
            ),
        )


class ReferencedAgentCapabilityNotFoundError(AgentHandlersServiceError):
    """Raised when an agent handler includes or excludes a capability that the handler it
    references does not have.
    """

    code = "REFERENCED_AGENT_CAPABILITY_NOT_FOUND_ERROR"

    def __init__(
        self,
        agent_handler_str: str,
        referenced_handler_str: str,
        agent_capability_names: list[str],
    ):
        super().__init__(
            message=(
                f"Failed to load agent handler {agent_handler_str}. It references "
                f"capabilities that agent handler {referenced_handler_str} does not "
                f"have: {', '.join(repr(name) for name in agent_capability_names)}."
            ),
        )


class ConflictingAgentCapabilityNameError(AgentHandlersServiceError):
    """Raised when an agent handler would get two different capabilities with the same
    name, from its own capabilities and the handlers it references.
    """

    code = "CONFLICTING_AGENT_CAPABILITY_NAME_ERROR"

    def __init__(
        self,
        agent_handler_str: str,
        agent_capability_name: str,
        source_handler_str: str,
        conflicting_source_handler_str: str,
    ):
        super().__init__(
            message=(
                f"Failed to load agent handler {agent_handler_str}. Its capability "
                f"'{agent_capability_name}' comes from both agent handler "
                f"{source_handler_str} and agent handler "
                f"{conflicting_source_handler_str}. Exclude it from a capability "
                f"reference to keep only one."
            ),
        )
