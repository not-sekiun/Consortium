from consortium.server.exceptions.api_exceptions.http_exceptions import (
    NotFoundError,
    UnprocessableEntityError,
)


class CredentialNotFoundError(NotFoundError):
    code = "CREDENTIAL_NOT_FOUND_ERROR"

    def __init__(self, credential_id: str):
        super().__init__(
            "Failed to find the requested credential. No credential was found with "
            f"the provided credential ID '{credential_id}'.",
        )


class InvalidCredentialFieldError(UnprocessableEntityError):
    code = "INVALID_CREDENTIAL_FIELD_ERROR"


class EmptyCredentialSecretError(UnprocessableEntityError):
    code = "EMPTY_CREDENTIAL_SECRET_ERROR"


# The create request named an `agent_id` that no registered agent has.
class UnknownCredentialAgentError(UnprocessableEntityError):
    code = "UNKNOWN_CREDENTIAL_AGENT_ERROR"
