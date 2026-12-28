import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Generator, Sequence
from typing import TYPE_CHECKING, BinaryIO, Literal, Protocol, TextIO

if TYPE_CHECKING:
    from consortium.framework.objects.repository_objects import (
        ArtifactProtocol,
        AssetProtocol,
    )


class AgentFileManagerServiceProtocol(Protocol):
    """Reads assets and manages artifacts for the agent that a capability runs for.

    Every artifact it stores is attributed to that agent and emits an `ARTIFACT_CREATED`
    event. Nothing else is limited to the agent: it can read every asset, and read,
    update and delete every artifact.
    """

    @abstractmethod
    def get_all_assets(self) -> Sequence[AssetProtocol]:
        """Returns all asset resources available to the agent.

        Returns:
            All asset resources. Empty if none have been uploaded.
        """

    @abstractmethod
    def get_asset(
        self,
        asset_id: str | uuid.UUID,
    ) -> AssetProtocol:
        """Returns a single asset resource by its ID.

        Args:
            asset_id: The ID of the asset resource to retrieve.

        Returns:
            The requested asset resource.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
        """

    @abstractmethod
    def get_all_artifacts(self) -> Sequence[ArtifactProtocol]:
        """Returns all artifact resources produced by agents.

        Returns:
            All artifact resources. Empty if none have been created.
        """

    @abstractmethod
    def get_artifact(
        self,
        artifact_id: str | uuid.UUID,
    ) -> ArtifactProtocol:
        """Returns a single artifact resource by its ID.

        Args:
            artifact_id: The ID of the artifact resource to retrieve.

        Returns:
            The requested artifact resource.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
        """

    @abstractmethod
    def read_asset(
        self,
        asset_id: str | uuid.UUID,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        """Reads the content of a file asset by its ID.

        Retrieves the asset and reads its content from disk. Content can be read as text
        or as raw bytes, and either eagerly (the whole content at once) or lazily as a
        generator of chunks for streaming large assets without loading them fully into
        memory.

        Args:
            asset_id: The ID of the asset to read.
            binary: When `True`, the content is read as raw bytes; when `False` (default)
                it is decoded to text using `encoding`.
            encoding: The text encoding used to decode the content when `binary` is
                `False`. Ignored when `binary` is `True`.
            chunk_size: When `None` (default) the entire content is read and returned in
                one piece. When set to a positive integer, a generator is returned that
                yields the content in chunks of at most this many bytes (binary) or
                characters (text), for streaming.

        Returns:
            The asset's content: a `str` (text) or `bytes` (binary) when `chunk_size` is
                `None`, otherwise a generator yielding successive `str` or `bytes` chunks.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
            IsADirectoryError: If the asset is a directory, which has no readable file
                content.
            RepositoryFileDoesNotExistError: If the asset is a file but no longer exists
                on disk. Raised immediately, even when `chunk_size` is set, unless the
                file is removed before the returned generator is first iterated.
            RepositoryResourceFileSystemError: If reading the file from disk fails for a
                reason other than it being missing (for example a permissions error).
                Raised immediately when `chunk_size` is `None`. When `chunk_size` is
                set, the file is not opened until the returned generator is first
                iterated, so this is raised while iterating instead, not when this
                method is called.
            LookupError: If `encoding` names an encoding Python does not recognize.
                Never raised when `binary` is `True`, since `encoding` is then ignored.
                Same timing as `RepositoryResourceFileSystemError` above.
            UnicodeDecodeError: If the file's content cannot be decoded using
                `encoding`. Never raised when `binary` is `True`. Same timing as
                `RepositoryResourceFileSystemError` above.
        """

    @abstractmethod
    def read_artifact(
        self,
        artifact_id: str | uuid.UUID,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        """Reads the content of a file artifact by its ID.

        Retrieves the artifact and reads its content from disk. Content can be read as
        text or as raw bytes, and either eagerly (the whole content at once) or lazily as
        a generator of chunks for streaming large artifacts without loading them fully
        into memory.

        Args:
            artifact_id: The ID of the artifact to read.
            binary: When `True`, the content is read as raw bytes; when `False` (default)
                it is decoded to text using `encoding`.
            encoding: The text encoding used to decode the content when `binary` is
                `False`. Ignored when `binary` is `True`.
            chunk_size: When `None` (default) the entire content is read and returned in
                one piece. When set to a positive integer, a generator is returned that
                yields the content in chunks of at most this many bytes (binary) or
                characters (text), for streaming.

        Returns:
            The artifact's content: a `str` (text) or `bytes` (binary) when `chunk_size`
                is `None`, otherwise a generator yielding successive `str` or `bytes`
                chunks.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
            IsADirectoryError: If the artifact is a directory, which has no readable file
                content.
            RepositoryFileDoesNotExistError: If the artifact is a file but no longer
                exists on disk. Raised immediately, even when `chunk_size` is set, unless
                the file is removed before the returned generator is first iterated.
            RepositoryResourceFileSystemError: If reading the file from disk fails for a
                reason other than it being missing (for example a permissions error).
                Raised immediately when `chunk_size` is `None`. When `chunk_size` is
                set, the file is not opened until the returned generator is first
                iterated, so this is raised while iterating instead, not when this
                method is called.
            LookupError: If `encoding` names an encoding Python does not recognize.
                Never raised when `binary` is `True`, since `encoding` is then ignored.
                Same timing as `RepositoryResourceFileSystemError` above.
            UnicodeDecodeError: If the file's content cannot be decoded using
                `encoding`. Never raised when `binary` is `True`. Same timing as
                `RepositoryResourceFileSystemError` above.
        """

    @abstractmethod
    async def create_artifact_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        name: str | None = None,
        description: str = "",
    ) -> ArtifactProtocol:
        """Creates a new artifact file from in-memory or streamed content.

        The content is written to a new file in the artifacts repository and attributed
        to the owning agent.

        Args:
            content: The content to write into the new artifact file, supplied either
                directly as text/bytes or as an open text/binary stream to read from.
            name: A human-readable display name for the artifact. When `None`, the
                artifact's generated UUID is used as its name.
            description: A short human-readable description of the artifact. Defaults to
                an empty string when omitted.

        Returns:
            The newly created artifact file resource, attributed to the owning agent.

        Raises:
            AgentNotFoundError: If the owning agent is no longer registered.
            RepositoryResourceFileSystemError: If the artifact file cannot be written to
                disk.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
            UnicodeDecodeError: If `content` is a text stream whose underlying data
                cannot be decoded while it is being read to write the artifact file.
        """

    @abstractmethod
    async def add_artifact_file(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> ArtifactProtocol:
        """Registers an existing file on disk as an artifact.

        No new content is written: the file at `path` is moved (or copied when
        `copy=True`) into the artifacts repository and attributed to the owning agent.

        Args:
            path: Filesystem path to the existing file to ingest as an artifact.
            name: A human-readable display name for the artifact. When `None`, the
                original filename is used.
            description: A short human-readable description of the artifact. Defaults to
                an empty string when omitted.
            copy: When `False` (default) the source file is moved into the repository,
                leaving nothing at the original path. When `True` the source file is
                copied and the original is left in place.

        Returns:
            The newly registered artifact file resource, attributed to the owning agent.

        Raises:
            AgentNotFoundError: If the owning agent is no longer registered.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the artifacts repository.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def create_artifact_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        name: str | None = None,
        description: str = "",
    ) -> ArtifactProtocol:
        """Creates a new artifact directory, optionally populated from existing content.

        An empty directory is created in the artifacts repository, or, when `content` is
        provided, it is populated from that content. How `content` is interpreted depends
        on its type: raw bytes and open binary streams are unpacked as archive content
        using `archive_file_format`, while a `str` or `pathlib.Path` is treated as a path
        to an existing source directory whose tree is copied in. The directory is
        attributed to the owning agent.

        Args:
            content: Archive content to unpack into the new directory, supplied as raw
                bytes or an open binary stream, or a path to an existing source directory
                to copy in. When `None`, an empty directory is created.
            archive_file_format: The archive format used to interpret `content` when
                unpacking. Must be set whenever `content` is archive content; ignored
                when `content` is a source directory path or `None`.
            name: A human-readable display name for the artifact. When `None`, the
                artifact's generated UUID is used as its name.
            description: A short human-readable description of the artifact. Defaults to
                an empty string when omitted.

        Returns:
            The newly created artifact directory resource, attributed to the owning
                agent.

        Raises:
            AgentNotFoundError: If the owning agent is no longer registered.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` is archive
                content that cannot be unpacked as `archive_file_format`, or if
                `archive_file_format` is not set.
            RepositoryResourceFileSystemError: If the artifact directory cannot be
                created, or the source directory or archive cannot be copied or
                unpacked into it.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def add_artifact_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> ArtifactProtocol:
        """Registers an existing directory on disk as an artifact.

        No new directory is created: the directory at `path` is moved (or copied when
        `copy=True`) into the artifacts repository and attributed to the owning agent.

        Args:
            path: Filesystem path to the existing directory to ingest as an artifact.
            name: A human-readable display name for the artifact. When `None`, the
                original directory name is used.
            description: A short human-readable description of the artifact. Defaults to
                an empty string when omitted.
            copy: When `False` (default) the source directory is moved into the
                repository, leaving nothing at the original path. When `True` the source
                directory is copied and the original is left in place.

        Returns:
            The newly registered artifact directory resource, attributed to the owning
                agent.

        Raises:
            AgentNotFoundError: If the owning agent is no longer registered.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                artifacts repository.
            RepositoryDatabaseError: If the artifact metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def update_artifact(
        self,
        artifact_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> ArtifactProtocol:
        """Updates an artifact's name and description.

        The producing agent recorded when the artifact was created cannot be changed. An
        `ARTIFACT_UPDATED` event is emitted.

        Args:
            artifact_id: The ID of the artifact to update.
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
    async def delete_artifact(self, artifact_id: str | uuid.UUID) -> None:
        """Deletes an artifact from disk and the repository.

        An `ARTIFACT_DELETED` event is emitted. An artifact whose file or directory is
        already missing from disk is deleted successfully.

        Args:
            artifact_id: The ID of the artifact to delete.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
            RepositoryResourceFileSystemError: If the artifact's file or directory exists
                on disk but cannot be deleted.
            RepositoryDatabaseError: If the metadata cannot be deleted from SQL.
        """
