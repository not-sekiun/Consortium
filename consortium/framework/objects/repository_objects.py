import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Generator
from datetime import datetime
from typing import TYPE_CHECKING, Protocol

from pydantic import JsonValue

from consortium.framework.objects.user_account_objects import UserAccount

if TYPE_CHECKING:
    from consortium.framework.objects.agent_objects import AgentProtocol
    from consortium.framework.objects.agent_template_objects import (
        AgentTemplateProtocol,
    )


class RepositoryResourceProtocol(Protocol):
    """A file or directory in one of the server's repositories.

    Attributes:
        resource_id: The unique ID of the resource.
        name: The display name of the resource.
        description: A description of the resource.
        path: Where the content is stored on the server.
        is_directory: Whether the resource is a directory rather than a file.
        datetime_created: When the resource was created, in UTC.
        data: What the repository records about where the resource came from.
        exists_on_disk: Whether the content is on disk.
        size: The size in bytes, or `None` if the content is not on disk or part of a
            directory cannot be read.
        datetime_modified: When the content was last modified, in UTC, or `None` if it is
            not on disk.
    """

    resource_id: uuid.UUID
    name: str
    description: str
    path: pathlib.Path
    is_directory: bool
    datetime_created: datetime
    data: dict[str, JsonValue]
    exists_on_disk: bool
    size: int | None
    datetime_modified: datetime | None

    @abstractmethod
    def read(
        self,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        """Reads the content of a file. A directory cannot be read.

        Args:
            binary: Whether to read bytes rather than text.
            encoding: The encoding of the text. Ignored when `binary` is `True`.
            chunk_size: The most bytes or characters to read at a time. When `None`, the
                whole file is read at once.

        Returns:
            The content, or a generator of its chunks when `chunk_size` is given.

        Raises:
            AttributeError: If the resource is a directory.
            RepositoryFileDoesNotExistError: If the file is not on disk.
            RepositoryResourceFileSystemError: If the file cannot be read. When
                `chunk_size` is given, this and the errors below are raised while
                iterating.
            LookupError: If `encoding` is not a known encoding.
            UnicodeDecodeError: If the file is not valid text in `encoding`.
        """

    @abstractmethod
    async def to_json(
        self, include_checksum: bool = False, force_checksum_refresh: bool = False
    ) -> dict[str, JsonValue]:
        """Serializes the resource to a JSON-compatible dictionary.

        Its `data` also holds a reference to what the resource came from, as it is now:
        what identifies and names it, not all of its details. It is `None` if that no
        longer exists.

        Args:
            include_checksum: Whether to compute the MD5 checksum of the content.
            force_checksum_refresh: Whether to compute the checksum again even if the
                content has not changed since the last time.

        Raises:
            RepositoryResourceFileSystemError: If the content cannot be read.
            UserAccountsDatabaseError: If the resource is an asset and the account that
                uploaded it cannot be read from the database.
        """


class AssetProtocol(RepositoryResourceProtocol, Protocol):
    """A file or directory that a user uploaded to the server."""

    @abstractmethod
    async def resolve_user_account(self) -> UserAccount | None:
        """Returns the account that uploaded the asset, as it is now.

        Returns:
            The account, or `None` if the asset records none or it no longer exists.

        Raises:
            UserAccountsDatabaseError: If the account cannot be read from the database.
        """


class ArtifactProtocol(RepositoryResourceProtocol, Protocol):
    """A file or directory that an agent produced."""

    @property
    @abstractmethod
    def resolved_agent(self) -> AgentProtocol | None:
        """The agent that produced the artifact, or `None` if the artifact records none
        or it no longer exists.
        """


class PayloadProtocol(RepositoryResourceProtocol, Protocol):
    """A file or directory that an agent generator built."""

    @property
    @abstractmethod
    def agent_type(self) -> str:
        """The name of the agent type recorded when the payload was created."""

    @property
    @abstractmethod
    def resolved_agent_template(self) -> AgentTemplateProtocol | None:
        """The agent template that the payload was built from, or `None` if the payload
        records none or it no longer exists.
        """
