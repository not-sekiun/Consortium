class HarnessError(Exception):
    """Base class for Consortium harness errors."""


class ModelConfigError(HarnessError, ValueError):
    """The configuration could not be read or the model could not be initialized."""


class BackendUnavailableError(HarnessError, ImportError):
    """The selected LLM backend or one of its dependencies is unavailable."""


class AgentRunError(HarnessError):
    """The agent could not complete a model request."""


class ServerRequestError(HarnessError):
    """A request to the Consortium server failed."""


class ServerNotConnectedError(HarnessError):
    """A request named a server that the harness is not connected to."""
