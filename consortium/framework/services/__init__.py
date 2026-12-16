"""The server API: what an extension can ask of the server.

Every extension reaches the server through `self.server`, a
[`ServerAPI`][consortium.framework.services.ServerAPI]. It is grouped by area:

- `self.server.listeners`: [`ListenersAPI`][consortium.framework.services.ListenersAPI]
- `self.server.agent_generators`:
  [`AgentGeneratorsAPI`][consortium.framework.services.AgentGeneratorsAPI]
- `self.server.events`: [`EventsAPI`][consortium.framework.services.EventsAPI]
- `self.server.release` and `self.server.consortium_root`: facts about the installation.

Each of these is an interface: the server provides the implementation, so an extension
depends only on this package and never imports `consortium.server`. Errors are in
[`consortium.framework.services.errors`][consortium.framework.services.errors].

Example:
    ```python
    from consortium.framework.plugins import BasePlugin
    from consortium.framework.services import EventType


    class Plugin(BasePlugin):
        ...

        async def on_setup(self) -> None:
            self.server.events.subscribe(EventType.START_SERVER, self._report)

        async def on_teardown(self) -> None:
            self.server.events.unsubscribe(EventType.START_SERVER, self._report)

        async def _report(self, event) -> None:
            listeners = self.server.listeners.get_all()
            self.event_logger.info(f"{len(listeners)} listener(s) on the server.")
    ```

The older `self.services` gives the server's raw internal services. It still works, but
it is not a stable API: use `self.server` for anything it covers.
"""

from consortium.framework.services.agent_generators import AgentGeneratorsAPI
from consortium.framework.services.events import (
    Event,
    EventHandler,
    EventsAPI,
    EventType,
)
from consortium.framework.services.listeners import ListenersAPI
from consortium.framework.services.server import ReleaseInfo, ServerAPI

__all__ = [
    "AgentGeneratorsAPI",
    "Event",
    "EventHandler",
    "EventType",
    "EventsAPI",
    "ListenersAPI",
    "ReleaseInfo",
    "ServerAPI",
]
