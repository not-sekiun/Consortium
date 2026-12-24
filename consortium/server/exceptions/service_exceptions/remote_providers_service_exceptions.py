from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class RemoteProvidersServiceError(BaseServiceError):
    """Base exception for all errors that occur within the remote providers service."""

    code = "REMOTE_PROVIDERS_SERVICE_ERROR"


class InvalidRemoteAgentTemplateError(RemoteProvidersServiceError):
    """Raised when a remote provider registers an agent template that is not valid."""

    code = "INVALID_REMOTE_AGENT_TEMPLATE_ERROR"

    def __init__(self, label: str, reason: str):
        super().__init__(
            message=f"Failed to register the agent template '{label}'. {reason}"
        )


class RemoteAgentTemplateNotFoundError(RemoteProvidersServiceError):
    """Raised when a remote provider has not registered an agent template with the
    label."""

    code = "REMOTE_AGENT_TEMPLATE_NOT_FOUND_ERROR"

    def __init__(self, label: str):
        super().__init__(
            message=(
                f"The remote provider has no registered agent template with the label "
                f"'{label}'."
            )
        )
