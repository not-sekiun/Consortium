"""
Exception hierarchy:

- [`BaseServiceError`][consortium.server.exceptions.service_exceptions.base_service_exception.BaseServiceError]
    - [`AgentProfilesServiceError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfilesServiceError]
        - [`AgentProfileNotFoundError`][consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions.AgentProfileNotFoundError]

Invalid manifests, missing dependencies and duplicate labels raise the generic errors
of `extensions_service_exceptions`. A profile whose dependencies do not include the
handler that owns its agent type raises
[`UndeclaredAgentHandlerError`][consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions.UndeclaredAgentHandlerError].
"""

from consortium.server.exceptions.service_exceptions import (
    extensions_service_exceptions as ext_excs,
)
from consortium.server.exceptions.service_exceptions.base_service_exception import (
    BaseServiceError,
)


class AgentProfilesServiceError(BaseServiceError):
    """Base exception for all errors that occur within the agent profiles service.

    Attributes:
        code: A stable machine-readable string identifying the specific error.
        message: A human-readable description of what went wrong and, where possible,
            how to resolve it.
        detail: Optional structured context about the error, or None when there is
            none.
    """

    code = "AGENT_PROFILES_SERVICE_ERROR"


class AgentProfileNotFoundError(
    AgentProfilesServiceError,
    ext_excs.ExtensionNotFoundError,
):
    """Raised when the requested agent profile with the provided agent profile ID was not
    found in the agent profiles service.
    """

    code = "AGENT_PROFILE_NOT_FOUND_ERROR"

    _EXTENSION_TYPE = "agent profile"
