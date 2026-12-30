import pathlib
import uuid
from abc import abstractmethod
from collections.abc import Collection, Sequence
from typing import TYPE_CHECKING, BinaryIO, Literal, Protocol, TextIO

if TYPE_CHECKING:
    from consortium.api.models.repository_models import AssetSort
    from consortium.framework.objects.repository_objects import AssetProtocol


class AssetsServiceProtocol(Protocol):
    """Manages the assets that users upload.

    Attributes:
        repository_directory_path: The directory the assets are stored in.
    """

    repository_directory_path: pathlib.Path

    @abstractmethod
    def reserve_id(self) -> uuid.UUID:
        """Reserves and returns a new resource ID without creating any asset.

        The returned ID can later be passed as `resource_id` to one of the asset
        creation methods to claim it. Reserving an ID up front lets a caller learn the
        asset's ID before its file or directory exists on disk (for example to embed the
        ID inside the content that will be stored).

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
        user_account_id: str | uuid.UUID | None = None,
    ) -> AssetProtocol:
        """Creates a new asset file from in-memory or streamed content.

        The content is written to a new file on disk in the assets repository and an
        `ASSET_CREATED` event is emitted. When a `user_account_id` is supplied the
        uploading user account is resolved and recorded against the asset for
        attribution.

        Args:
            content: The content to write into the new asset file, supplied either
                directly as text/bytes or as an open text/binary stream to read the
                content from.
            name: A human-readable display name for the asset. When `None`, the asset's
                generated UUID is used as its name.
            description: A short human-readable description of the asset. Defaults to an
                empty string when omitted.
            resource_id: A previously reserved resource ID to claim for this asset. When
                `None`, a new ID is generated automatically.
            user_account_id: The ID of the user account that uploaded this asset,
                recorded for attribution. When `None`, the asset is stored with no
                uploading user account.

        Returns:
            The newly created asset file resource.

        Raises:
            UserAccountIDNotFoundError: If `user_account_id` is provided but no user
                account with that ID exists.
            UserAccountsDatabaseError: If `user_account_id` is provided but the user
                account cannot be read from the database.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If the file cannot be written to disk.
            RepositoryDatabaseError: If the asset metadata cannot be persisted to SQL.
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
        user_account_id: str | uuid.UUID | None = None,
    ) -> AssetProtocol:
        """Registers an existing file on disk as an asset.

        Unlike `create_file`, no new content is written: the file at `path` is
        moved (or copied when `copy=True`) into the assets repository, registered as a
        resource, and an `ASSET_CREATED` event is emitted. When a `user_account_id` is
        supplied the uploading user account is resolved and recorded for attribution.

        Args:
            path: Filesystem path to the existing file to ingest as an asset.
            name: A human-readable display name for the asset. When `None`, the original
                filename is used.
            description: A short human-readable description of the asset. Defaults to an
                empty string when omitted.
            resource_id: A previously reserved resource ID to claim for this asset. When
                `None`, a new ID is generated automatically.
            copy: When `False` (default) the source file is moved into the repository,
                leaving nothing at the original path. When `True` the source file is
                copied and the original is left in place.
            user_account_id: The ID of the user account that uploaded this asset,
                recorded for attribution. When `None`, the asset is stored with no
                uploading user account.

        Returns:
            The newly registered asset file resource.

        Raises:
            UserAccountIDNotFoundError: If `user_account_id` is provided but no user
                account with that ID exists.
            UserAccountsDatabaseError: If `user_account_id` is provided but the user
                account cannot be read from the database.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the repository.
            RepositoryDatabaseError: If the asset metadata cannot be persisted to SQL.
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
        user_account_id: str | uuid.UUID | None = None,
    ) -> AssetProtocol:
        """Creates a new asset directory, optionally populated from existing content.

        An empty directory is created on disk in the assets repository, or, when
        `content` is provided, it is populated from that content. How `content` is
        interpreted depends on its type: raw bytes and open binary streams are unpacked
        as archive content using `archive_file_format`, while a `str` or `pathlib.Path`
        is treated as a path to an existing source directory whose tree is copied in. An
        `ASSET_CREATED` event is emitted. When a `user_account_id` is supplied the
        uploading user account is resolved and recorded for attribution.

        Args:
            content: Archive content to unpack into the new directory, supplied as raw
                bytes or an open binary stream, or a path to an existing source directory
                to copy in. When `None`, an empty directory is created.
            archive_file_format: The archive format used to interpret `content` when
                unpacking. Must be set whenever `content` is archive content; ignored
                when `content` is a source directory path or `None`.
            name: A human-readable display name for the asset. When `None`, the asset's
                generated UUID is used as its name.
            description: A short human-readable description of the asset. Defaults to an
                empty string when omitted.
            resource_id: A previously reserved resource ID to claim for this asset. When
                `None`, a new ID is generated automatically.
            user_account_id: The ID of the user account that uploaded this asset,
                recorded for attribution. When `None`, the asset is stored with no
                uploading user account.

        Returns:
            The newly created asset directory resource.

        Raises:
            UserAccountIDNotFoundError: If `user_account_id` is provided but no user
                account with that ID exists.
            UserAccountsDatabaseError: If `user_account_id` is provided but the user
                account cannot be read from the database.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` is archive
                content that cannot be unpacked as `archive_file_format`, or if
                `archive_file_format` is not set.
            RepositoryResourceFileSystemError: If the directory cannot be created or the
                source directory or archive cannot be unpacked into it.
            RepositoryDatabaseError: If the asset metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def add_directory(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        resource_id: str | uuid.UUID | None = None,
        copy: bool = False,
        user_account_id: str | uuid.UUID | None = None,
    ) -> AssetProtocol:
        """Registers an existing directory on disk as an asset.

        Unlike `create_directory`, no new directory is created: the directory at
        `path` is moved (or copied when `copy=True`) into the assets repository,
        registered as a resource, and an `ASSET_CREATED` event is emitted. When a
        `user_account_id` is supplied the uploading user account is resolved and recorded
        for attribution.

        Args:
            path: Filesystem path to the existing directory to ingest as an asset.
            name: A human-readable display name for the asset. When `None`, the original
                directory name is used.
            description: A short human-readable description of the asset. Defaults to an
                empty string when omitted.
            resource_id: A previously reserved resource ID to claim for this asset. When
                `None`, a new ID is generated automatically.
            copy: When `False` (default) the source directory is moved into the
                repository, leaving nothing at the original path. When `True` the source
                directory is copied and the original is left in place.
            user_account_id: The ID of the user account that uploaded this asset,
                recorded for attribution. When `None`, the asset is stored with no
                uploading user account.

        Returns:
            The newly registered asset directory resource.

        Raises:
            UserAccountIDNotFoundError: If `user_account_id` is provided but no user
                account with that ID exists.
            UserAccountsDatabaseError: If `user_account_id` is provided but the user
                account cannot be read from the database.
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If an earlier attempt with `resource_id` failed
                and its content could not be removed from the repository.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                repository.
            RepositoryDatabaseError: If the asset metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def update(
        self,
        resource_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
    ) -> AssetProtocol:
        """Updates an asset's mutable metadata.

        `name` and `description` are updated in place when provided. The uploading user
        account recorded when the asset was created cannot be changed. An `ASSET_UPDATED`
        event is emitted.

        Args:
            resource_id: The ID of the asset to update.
            name: A new human-readable display name for the asset. When `None`, the
                existing name is preserved.
            description: A new description for the asset. When `None`, the existing
                description is preserved.

        Returns:
            The updated asset resource.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
            RepositoryDatabaseError: If the updated metadata cannot be persisted to SQL.
        """

    @abstractmethod
    async def delete(self, resource_id: str | uuid.UUID) -> None:
        """Deletes an asset from disk and the repository.

        The asset's metadata is snapshotted before removal so it can be carried on the
        emitted `ASSET_DELETED` event, then the resource is deleted from disk and
        deregistered.

        Args:
            resource_id: The ID of the asset to delete.

        An asset whose file or directory is already missing from the repository directory
        is deleted successfully: the record is deregistered and the event is still
        emitted.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
            RepositoryResourceFileSystemError: If the asset's file or directory exists on
                disk but cannot be deleted.
            RepositoryDatabaseError: If the metadata cannot be deleted from SQL.
        """

    @abstractmethod
    def get_all(
        self,
        user_account_id: str | uuid.UUID | None = None,
        ids: Collection[str | uuid.UUID] | None = None,
        id_prefix: str | None = None,
        search: str | None = None,
        sort: AssetSort = "datetime_created",
        limit: int | None = None,
        offset: int | None = None,
    ) -> Sequence[AssetProtocol]:
        """Returns the assets that match every filter, sorted and then paged.

        Without arguments, every asset is returned, oldest first.

        Args:
            user_account_id: Only assets recorded as uploaded by this user account,
                which may since have been deleted. A value that is not a valid UUID
                matches no assets.
            ids: Only assets with these IDs. An empty collection matches no assets. IDs
                that no asset has, and values that are not valid UUIDs, are left out.
            id_prefix: Only assets whose ID starts with this. Case and hyphens do not
                matter. A prefix that no UUID can have matches no assets.
            search: Only assets whose name or description contains this text, ignoring
                case. No character is a wildcard.
            sort: The field to sort by, or `-field` for descending. `name` ignores case.
                Assets with the same value are ordered by ID.
            limit: The most assets to return. When `None`, all matching assets are
                returned.
            offset: How many matching assets to skip, in the order of `sort`. Assets
                created, deleted or renamed between two calls can shift a page.

        Returns:
            The matching assets, both files and directories. Empty if none match.

        Raises:
            InvalidPageError: If `limit` is below 1 or `offset` is below 0.
        """

    @abstractmethod
    def get(
        self,
        resource_id: str | uuid.UUID,
    ) -> AssetProtocol:
        """Returns a single asset by its ID.

        Args:
            resource_id: The ID of the asset to retrieve.

        Returns:
            The requested asset resource, either a file or a directory depending on how
                it was created.

        Raises:
            ResourceNotFoundError: If no asset with the given ID exists.
        """
