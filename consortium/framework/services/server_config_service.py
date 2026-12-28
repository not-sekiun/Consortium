from abc import abstractmethod
from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from consortium.framework.objects.server_config_objects import ServerConfigProtocol


class ServerConfigServiceProtocol(Protocol):
    """Gives access to the configuration the server was started with."""

    @property
    @abstractmethod
    def server_config(self) -> ServerConfigProtocol:
        """Returns a read-only view of the active server configuration."""
