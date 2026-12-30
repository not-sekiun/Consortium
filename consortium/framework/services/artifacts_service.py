import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, BinaryIO, Literal, Protocol, TextIO

if TYPE_CHECKING:
    from consortium.api.models.repository_models import ArtifactSort
    from consortium.framework.objects.repository_objects import ArtifactProtocol


class ArtifactsServiceProtocol(Protocol):
    """Manages the artifacts that agents produce.

    Attributes:
        repository_directory_path: The directory the artifacts are stored in.
    """

    repository_directory_path: pathlib.Path

    @abstractmethod
    def reserve_id(self) -> uuid.UUID:
        """Reserves and returns a new resource ID without creating any artifact.

        The returned ID can later be passed as `resource_id` to one of the artifact
        creation methods to claim it. Reserving an ID up front lets a caller learn the
        artifact's ID before its file or directory exists on disk (for example to embed
        the ID inside the content that will be stored).

        Returns:
            The freshly reserved resource ID, unique across the repository.
        """

    @abstractmethod
    async def create_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        agent_id: str | uuid.UUID | None = None,
    ) -> ArtifactProtocol:
        """Creates a new artifact file from in-memory or streamed content.

        The content is written to a new file on disk in the artifacts repository and an
        `ARTIFACT_CREATED` event is emitted. When an `agent_id` is supplied the producing
        agent is resolved and recorded against the artifact for attribution.

        Args:
            content: The content to write into the new
                artifact file, supplied either directly as text/bytes or as an open
                text/binary stream to read the content from.
            name: A human-readable display name for the artifact. When
                `None`, the artifact's generated UUID is used as its name.
            description: A short human-readable description of the artifact.
                Defaults to an empty string when omitted.
            resource_id: A previously reserved resource ID to
                claim for this artifact. When `None`, a new ID is generated automatically.
            agent_id: The ID of the agent that produced this
                artifact, recorded for attribution. When `None`, the artifact is stored
                with no producing agent.

        Returns:
            The newly created artifact file resource.

        Raises:
            AgentNotFoundError: If `agent_id` is provided but no agent with that ID is
                registered.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If the file cannot be written to disk.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
            UnicodeDecodeError: If `content` is a text stream carrying content that
                cannot be decoded.
        """

    @abstractmethod
    async def add_file(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        copy: bool = False,
        agent_id: str | uuid.UUID | None = None,
    ) -> ArtifactProtocol:
        """Registers an existing file on disk as an artifact.

        Unlike `create_file`, no new content is written: the file at `path` is
        moved (or copied when `copy=True`) into the artifacts repository, registered as a
        resource, and an `ARTIFACT_CREATED` event is emitted. When an `agent_id` is
        supplied the producing agent is resolved and recorded for attribution.

        Args:
            path: Filesystem path to the existing file to ingest as
                an artifact.
            name: A human-readable display name for the artifact. When
                `None`, the original filename is used.
            description: A short human-readable description of the artifact.
                Defaults to an empty string when omitted.
            resource_id: A previously reserved resource ID to
                claim for this artifact. When `None`, a new ID is generated automatically.
            copy: When `False` (default) the source file is moved into the
                repository, leaving nothing at the original path. When `True` the source
                file is copied and the original is left in place.
            agent_id: The ID of the agent that produced this
                artifact, recorded for attribution. When `None`, the artifact is stored
                with no producing agent.

        Returns:
            The newly registered artifact file resource.

        Raises:
            AgentNotFoundError: If `agent_id` is provided but no agent with that ID is
                registered.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the repository.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def create_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        agent_id: str | uuid.UUID | None = None,
    ) -> ArtifactProtocol:
        """Creates a new artifact directory, optionally populated from existing content.

        An empty directory is created on disk in the artifacts repository, or, when
        `content` is provided, it is populated from that content. How `content` is
        interpreted depends on its type: raw bytes and open binary streams are unpacked
        as archive content using `archive_file_format`, while a `str` or `pathlib.Path`
        is treated as a path to an existing source directory whose tree is copied in. An
        `ARTIFACT_CREATED` event is emitted. When an `agent_id` is supplied the producing
        agent is resolved and recorded for attribution.

        Args:
            content: Archive content to unpack into the new directory, supplied as raw
                bytes or an open binary stream, or a path to an existing source directory
                to copy in. When `None`, an empty directory is created.
            archive_file_format: The archive format used to interpret `content` when
                unpacking. Must be set whenever `content` is archive content; ignored
                when `content` is a source directory path or `None`.
            name: A human-readable display name for the artifact. When
                `None`, the artifact's generated UUID is used as its name.
            description: A short human-readable description of the artifact.
                Defaults to an empty string when omitted.
            resource_id: A previously reserved resource ID to
                claim for this artifact. When `None`, a new ID is generated automatically.
            agent_id: The ID of the agent that produced this
                artifact, recorded for attribution. When `None`, the artifact is stored
                with no producing agent.

        Returns:
            The newly created artifact directory resource.

        Raises:
            AgentNotFoundError: If `agent_id` is provided but no agent with that ID is
                registered.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` is archive
                content that cannot be unpacked as `archive_file_format`, or if
                `archive_file_format` is not set.
            RepositoryResourceFileSystemError: If the directory cannot be created or the
                source directory or archive cannot be unpacked into it.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def add_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        copy: bool = False,
        agent_id: str | uuid.UUID | None = None,
    ) -> ArtifactProtocol:
        """Registers an existing directory on disk as an artifact.

        Unlike `create_directory`, no new directory is created: the directory at
        `path` is moved (or copied when `copy=True`) into the artifacts repository,
        registered as a resource, and an `ARTIFACT_CREATED` event is emitted. When an
        `agent_id` is supplied the producing agent is resolved and recorded for
        attribution.

        Args:
            path: Filesystem path to the existing directory to ingest
                as an artifact.
            name: A human-readable display name for the artifact. When
                `None`, the original directory name is used.
            description: A short human-readable description of the artifact.
                Defaults to an empty string when omitted.
            resource_id: A previously reserved resource ID to
                claim for this artifact. When `None`, a new ID is generated automatically.
            copy: When `False` (default) the source directory is moved into the
                repository, leaving nothing at the original path. When `True` the source
                directory is copied and the original is left in place.
            agent_id: The ID of the agent that produced this
                artifact, recorded for attribution. When `None`, the artifact is stored
                with no producing agent.

        Returns:
            The newly registered artifact directory resource.

        Raises:
            AgentNotFoundError: If `agent_id` is provided but no agent with that ID is
                registered.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                repository.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def update(
        self,
        resource_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> ArtifactProtocol:
        """Updates an artifact's mutable metadata.

        `name` and `description` are updated in place when provided. The producing agent
        recorded when the artifact was created cannot be changed. An `ARTIFACT_UPDATED`
        event is emitted.

        Args:
            resource_id: The ID of the artifact to update.
            name: A new human-readable display name for the artifact. When `None`, the
                existing name is preserved.
            description: A new description for the artifact. When `None`, the existing
                description is preserved.

        Returns:
            The updated artifact resource.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
            RepositoryDatabaseError: If the updated metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        """Deletes an artifact from disk and the repository.

        The artifact's metadata is snapshotted before removal so it can be carried on the
        emitted `ARTIFACT_DELETED` event, then the resource is deleted from disk and
        deregistered.

        Args:
            resource_id: The ID of the artifact to delete.

        An artifact whose file or directory is already missing from the repository
        directory is deleted successfully: the record is deregistered and the event is
        still emitted.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
            RepositoryResourceFileSystemError: If the artifact's file or directory exists
                on disk but cannot be deleted.
            RepositoryDatabaseError: If the metadata cannot be deleted from SQL.
        """

    @abstractmethod
    def get_all(
        self,
        agent_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: ArtifactSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[ArtifactProtocol]:
        """Returns the artifacts that match every filter, sorted and then paged.

        Without arguments, every artifact is returned, oldest first.

        Args:
            agent_id: Only artifacts recorded as produced by this agent, which may since
                have been removed. A value that is not a valid UUID matches no
                artifacts.
            ids: Only artifacts with these IDs. An empty collection matches no
                artifacts. IDs that no artifact has, and values that are not valid
                UUIDs, are left out.
            id_prefix: Only artifacts whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no artifacts.
            search: Only artifacts whose name or description contains this text,
                ignoring case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Artifacts with the same value are ordered by ID.
            limit: The most artifacts to return. When `None`, all matching artifacts are
                returned.
            offset: How many matching artifacts to skip, in the order of `sort`.
                Artifacts created, deleted or renamed between two calls can shift a
                page.

        Returns:
            The matching artifacts, both files and directories. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get(
        self,
        resource_id: str | uuid.UUID,
    ) -> ArtifactProtocol:
        """Returns a single artifact by its ID.

        Args:
            resource_id: The ID of the artifact to retrieve.

        Returns:
            The requested artifact resource, either a file or a directory depending
                on how it was created.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
        """
