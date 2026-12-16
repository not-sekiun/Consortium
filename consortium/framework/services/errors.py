"""Errors raised by the server API (`self.server`).

Catch the classes in this module rather than importing the server's own exceptions. The
server raises more specific subclasses carrying a detailed message, so `str(exc)` is
always worth logging, but their names and modules are not part of the API and may change.

The three server API base classes are:

- [`ServerAPIError`][consortium.framework.services.errors.ServerAPIError]: base of the
  errors below that the server API defines itself.
    - [`NotFoundError`][consortium.framework.services.errors.NotFoundError]
    - [`AlreadySubscribedError`][consortium.framework.services.errors.AlreadySubscribedError]
    - [`NotSubscribedError`][consortium.framework.services.errors.NotSubscribedError]

The remaining classes are raised by the extensions themselves (a template rejecting its
parameters, a listener failing to start) and are re-exported here so every error the
server API documents can be imported from one place.
"""

from consortium.framework._core.framework_exceptions.agent_templates_framework_exceptions import (
    AgentTemplateOptionError,
)
from consortium.framework._core.framework_exceptions.listener_templates_framework_exceptions import (
    ListenerTemplateOptionError,
)
from consortium.framework._core.framework_exceptions.listeners_framework_exceptions import (
    ListenerAlreadyRunningError,
    ListenerFatalError,
    ListenerNotRunningError,
    ListenerStartError,
    ListenerStopError,
)


class ServerAPIError(Exception):
    """Base class for the errors the server API defines.

    Catch this to handle any of them at once.
    """


class NotFoundError(ServerAPIError):
    """No object exists with the ID you asked for.

    Raised for listeners, listener templates, agent generators and agent templates. The
    message names the kind of object and the ID that was not found.
    """


class AlreadySubscribedError(ServerAPIError):
    """The handler is already subscribed to that event type.

    Subscribing the same handler twice to one event type is refused, so the handler is
    never called twice for a single event.
    """


class NotSubscribedError(ServerAPIError):
    """The handler is not subscribed to that event type, so it cannot be unsubscribed."""


__all__ = [
    "AgentTemplateOptionError",
    "AlreadySubscribedError",
    "ListenerAlreadyRunningError",
    "ListenerFatalError",
    "ListenerNotRunningError",
    "ListenerStartError",
    "ListenerStopError",
    "ListenerTemplateOptionError",
    "NotFoundError",
    "NotSubscribedError",
    "ServerAPIError",
]
