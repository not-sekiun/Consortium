from pydantic import JsonValue

from consortium.framework.signal_exceptions.base_signal_exception import (
    BaseSignalException,
)


class AgentRegistrationDeniedError(BaseSignalException):
    """Raise this exception from an `ON_REGISTERED` agent hook to deliberately reject
    the registering agent and roll back its registration."""

    def __init__(
        self,
        message: str = "Agent registration was denied by an agent hook.",
        detail: dict[str, JsonValue] | None = None,
    ) -> None:
        super().__init__(message=message, detail=detail)
