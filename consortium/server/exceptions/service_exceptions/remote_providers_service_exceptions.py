"""
Exception hierarchy:

- [`BaseServiceError`][consortium.framework.service_exceptions.base_service_exception.BaseServiceError]
    - [`RemoteProvidersServiceError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.RemoteProvidersServiceError]
        - [`RemoteProviderNotFoundError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.RemoteProviderNotFoundError]
        - [`InvalidRemoteAgentTemplateError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.InvalidRemoteAgentTemplateError]
        - [`RemoteAgentTemplateNotFoundError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.RemoteAgentTemplateNotFoundError]
        - [`InvalidRemoteListenerTemplateError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.InvalidRemoteListenerTemplateError]
        - [`RemoteListenerRunNotFoundError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.RemoteListenerRunNotFoundError]
        - [`RemoteAgentGeneratorRunNotFoundError`][consortium.server.exceptions.service_exceptions.remote_providers_service_exceptions.RemoteAgentGeneratorRunNotFoundError]
"""

from consortium.framework.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class RemoteProvidersServiceError(BaseServiceError):
    """Base exception for all errors that occur within the remote providers service."""

    code = "REMOTE_PROVIDERS_SERVICE_ERROR"


class RemoteProviderNotFoundError(RemoteProvidersServiceError):
    """Raised when no connected remote provider has the provider ID."""

    code = "REMOTE_PROVIDER_NOT_FOUND_ERROR"

    def __init__(self, provider_id: str):
        super().__init__(
            message=(
                f"Failed to find the requested remote provider. No connected remote "
                f"provider was found with the provided provider ID '{provider_id}'."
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


# The message of the next two leaves out the run ID, because the service logs it: the ID can
# be that of a run of the other kind, and whoever has it can act for that run.
class RemoteListenerRunNotFoundError(RemoteProvidersServiceError):
    """Raised when no remote provider runs a listener with the run ID."""

    code = "REMOTE_LISTENER_RUN_NOT_FOUND_ERROR"

    def __init__(self):
        super().__init__(message="No listener is running with the provided run ID.")


class RemoteAgentGeneratorRunNotFoundError(RemoteProvidersServiceError):
    """Raised when no remote provider runs an agent generator with the run ID."""

    code = "REMOTE_AGENT_GENERATOR_RUN_NOT_FOUND_ERROR"

    def __init__(self):
        super().__init__(
            message="No agent generator is running with the provided run ID."
        )
