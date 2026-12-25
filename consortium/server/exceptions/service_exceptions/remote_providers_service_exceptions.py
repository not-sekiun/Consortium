from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class RemoteProvidersServiceError(BaseServiceError):
    """Base exception for all errors that occur within the remote providers service."""

    code = "REMOTE_PROVIDERS_SERVICE_ERROR"


class RemoteProviderNotFoundError(RemoteProvidersServiceError):
    """Raised when no connected remote provider has the session ID."""

    code = "REMOTE_PROVIDER_NOT_FOUND_ERROR"

    def __init__(self, session_id: str):
        super().__init__(
            message=(
                f"Failed to find the requested remote provider. No connected remote "
                f"provider was found with the provided session ID '{session_id}'."
            )
        )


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


class InvalidRemoteListenerTemplateError(RemoteProvidersServiceError):
    """Raised when a remote provider registers a listener template that is not valid."""

    code = "INVALID_REMOTE_LISTENER_TEMPLATE_ERROR"

    def __init__(self, label: str, reason: str):
        super().__init__(
            message=f"Failed to register the listener template '{label}'. {reason}"
        )


class RemoteListenerRunNotFoundError(RemoteProvidersServiceError):
    """Raised when no remote provider runs a listener with the run ID."""

    code = "REMOTE_LISTENER_RUN_NOT_FOUND_ERROR"

    def __init__(self, run_id: str):
        super().__init__(message=f"No listener is running with the run ID '{run_id}'.")


class RemoteBuildNotFoundError(RemoteProvidersServiceError):
    """Raised when a remote provider has no running build with the given IDs."""

    code = "REMOTE_BUILD_NOT_FOUND_ERROR"

    def __init__(self, build_id: str):
        super().__init__(
            message=(
                f"The session has no running build '{build_id}' with this payload ID."
            )
        )
