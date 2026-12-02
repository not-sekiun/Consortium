import uuid
from typing import TYPE_CHECKING

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    import pathlib
    from collections.abc import Generator
    from typing import BinaryIO, Literal, TextIO

    from consortium.server.objects.agent_objects import Agent
    from consortium.server.objects.artifact_objects import Artifact
    from consortium.server.objects.asset_objects import Asset
    from consortium.server.services.artifacts_service import ArtifactsService
    from consortium.server.services.assets_service import AssetsService


class AgentFileManagerService:
    def __init__(
        self,
        agent: Agent,
        assets_service: AssetsService,
        artifacts_service: ArtifactsService,
    ) -> None:
        # The agent file manager service is the agent-facing facade over the shared
        # assets and artifacts services. Assets are the pool of uploaded files an agent
        # may read; artifacts are the files and directories an agent produces. Every
        # artifact written through this facade is attributed to the owning agent by
        # threading its agent ID into the artifacts service, which resolves it into a
        # stored agent reference.
        # Not an isolation boundary: writes are attributed to the owning agent but reads
        # are unscoped, so any agent can read every asset and artifact. Ownership is
        # attribution only, per the authorization model in AGENTS.md.
        self._agent = agent
        self._assets_service = assets_service
        self._artifacts_service = artifacts_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Agent File Manager Service ({self._agent})"

    def __repr__(self) -> str:
        return f"AgentFileManagerService(agent={self._agent!r})"

    @log_and_propagate_error_on_service_method
    def get_all_assets(self) -> list[Asset]:
        """Returns all asset resources available to the agent.

        Returns:
            A list of all asset resources. Empty if none have been uploaded.
        """
        return self._assets_service.get_all_assets()

    @log_and_propagate_error_on_service_method
    def get_asset_by_asset_id(
        self,
        asset_id: str | uuid.UUID,
    ) -> Asset:
        """Returns a single asset resource by its ID.

        Args:
            asset_id: The ID of the asset resource to retrieve.

        Returns:
            The requested asset resource.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
        """
        return self._assets_service.get_asset_by_resource_id(
            resource_id=asset_id,
        )

    @log_and_propagate_error_on_service_method
    def get_all_artifacts(self) -> list[Artifact]:
        """Returns all artifact resources produced by agents.

        Returns:
            A list of all artifact resources. Empty if none have been created.
        """
        return self._artifacts_service.get_all_artifacts()

    @log_and_propagate_error_on_service_method
    def get_artifact_by_artifact_id(
        self,
        artifact_id: str | uuid.UUID,
    ) -> Artifact:
        """Returns a single artifact resource by its ID.

        Args:
            artifact_id: The ID of the artifact resource to retrieve.

        Returns:
            The requested artifact resource.

        Raises:
            ResourceNotFoundError: If no artifact with the given ID exists.
        """
        return self._artifacts_service.get_artifact_by_resource_id(
            resource_id=artifact_id,
        )

    @log_and_propagate_error_on_service_method
    def read_asset_by_asset_id(
        self,
        asset_id: str | uuid.UUID,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        """Reads the content of a file asset by its ID.

        Retrieves the asset and reads its content from disk. The full read spectrum of
        the underlying repository file is exposed: content can be read as text or as raw
        bytes, and either eagerly (the whole content at once) or lazily as a generator of
        chunks for streaming large assets without loading them fully into memory.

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
                on disk. Always raised immediately, before any content is read, even
                when `chunk_size` is set: existence is checked before the generator is
                built.
            RepositoryResourceFileSystemError: If reading the file from disk fails for a
                reason other than it being missing (for example a permissions error).
                Raised immediately when `chunk_size` is `None`. When `chunk_size` is
                set, the file is not opened until the returned generator is first
                iterated, so this is raised on that first iteration instead, not when
                this method is called.
            LookupError: If `encoding` names an encoding Python does not recognize.
                Never raised when `binary` is `True`, since `encoding` is then ignored.
                Same call-time-versus-first-iteration timing as
                `RepositoryResourceFileSystemError` above.
            UnicodeDecodeError: If the file's content cannot be decoded using
                `encoding`. Never raised when `binary` is `True`. Same timing as
                `LookupError` above.
        """
        asset = self.get_asset_by_asset_id(asset_id=asset_id)
        # Directory assets have no single readable content stream; reading one as a file
        # is a caller error, so surface it explicitly rather than letting the missing
        # `read` attribute raise an opaque AttributeError.
        if asset.is_directory:
            raise IsADirectoryError(
                f"Asset '{asset_id}' is a directory and cannot be read as a file"
            )
        return asset.read(
            binary=binary,
            encoding=encoding,
            chunk_size=chunk_size,
        )

    @log_and_propagate_error_on_service_method
    async def create_artifact_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        name: str | None = None,
        description: str = "",
    ) -> Artifact:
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
            RepositoryMetadataFileSystemError: If the repository's metadata file cannot
                be written to disk after the artifact file is created.
            UnicodeDecodeError: If `content` is a text stream whose underlying data
                cannot be decoded while it is being read to write the artifact file.
                Left unwrapped: it describes the content supplied rather than a
                failure of the artifacts repository itself.
        """
        return await self._artifacts_service.create_artifact_file(
            content=content,
            name=name,
            description=description,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_artifact_file(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Artifact:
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
            RepositoryMetadataFileSystemError: If the repository's metadata file cannot
                be written to disk afterwards.
        """
        return await self._artifacts_service.add_artifact_file(
            path=path,
            name=name,
            description=description,
            copy=copy,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def create_artifact_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        name: str | None = None,
        description: str = "",
    ) -> Artifact:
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
            RepositoryMetadataFileSystemError: If the repository's metadata file cannot
                be written to disk after the artifact directory is created.
        """
        return await self._artifacts_service.create_artifact_directory(
            content=content,
            archive_file_format=archive_file_format,
            name=name,
            description=description,
            agent_id=self._agent.agent_id,
        )

    @log_and_propagate_error_on_service_method
    async def add_artifact_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        copy: bool = False,
    ) -> Artifact:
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
            RepositoryMetadataFileSystemError: If the repository's metadata file cannot
                be written to disk afterwards.
        """
        return await self._artifacts_service.add_artifact_directory(
            path=path,
            name=name,
            description=description,
            copy=copy,
            agent_id=self._agent.agent_id,
        )
