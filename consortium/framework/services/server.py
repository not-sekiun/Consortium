import pathlib
from abc import abstractmethod
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from consortium.framework.services.agent_generators import AgentGeneratorsAPI
from consortium.framework.services.events import EventsAPI
from consortium.framework.services.listeners import ListenersAPI


class ReleaseInfo(BaseModel):
    """A Consortium release: the contents of a `release.json` file.

    Compare releases by `version`, never by date: `datetime_released` is unset for
    development and pre-release builds.

    Attributes:
        version: The release's version, a PEP 440 version string such as `0.1.0a1`.
        codename: The name of the feature release this version belongs to.
        datetime_released: When the release was published, or `None` if it has not
            been.
    """

    model_config = ConfigDict(frozen=True)

    version: str
    codename: str
    datetime_released: datetime | None


class ServerAPI(Protocol):
    """The server, as seen by an extension.

    Every extension reaches it as `self.server` once the server has loaded it. It is
    grouped by area: `self.server.listeners`, `self.server.agent_generators` and
    `self.server.events`, plus a few read-only facts about the installation.

    Everything here is a stable API for extensions. The server's own services, on
    `self.services`, are internal and may change without notice.
    """

    @property
    @abstractmethod
    def listeners(self) -> ListenersAPI:
        """Create, find, start and stop listeners."""

    @property
    @abstractmethod
    def agent_generators(self) -> AgentGeneratorsAPI:
        """Create and find agent generators."""

    @property
    @abstractmethod
    def events(self) -> EventsAPI:
        """Subscribe to the server's events."""

    @property
    @abstractmethod
    def release(self) -> ReleaseInfo:
        """The release of Consortium the server is running."""

    @property
    @abstractmethod
    def consortium_root(self) -> pathlib.Path:
        """The root directory of the Consortium installation the server runs from.

        This is the project checkout holding `pyproject.toml`, not the data directory.
        Store an extension's own files under its `root_directory` instead.
        """


__all__ = ["ReleaseInfo", "ServerAPI"]
