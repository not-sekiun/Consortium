import asyncio
import functools
import pathlib
import shutil
import uuid
from collections.abc import Callable, Coroutine
from typing import Any, BinaryIO, Literal, TextIO

from loguru import logger
from pydantic import BaseModel, JsonValue, ValidationError

from consortium.server.database.repository_database import RepositoryDatabase
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryDirectoryDoesNotExistError,
    RepositoryFileDoesNotExistError,
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryDatabaseError,
    RepositoryResourceDataSchemaError,
    ResourceAlreadyExistsError,
    ResourceIDReservationNotFoundError,
    ResourceNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.utils.error_utils import format_validation_error
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors
from consortium.server.utils.uuid_utils import normalize_uuid

# Resource path inspection failures during metadata load share the object-layer
# filesystem error so callers handle every resource filesystem fault through one type.
_wrap_resource_filesystem_errors = functools.partial(
    wrap_filesystem_errors,
    RepositoryResourceFileSystemError,
)


def _stat_exists(path: pathlib.Path) -> bool:
    with _wrap_resource_filesystem_errors(
        operation="inspect the repository resource", path=path
    ):
        try:
            path.stat()
            return True
        except FileNotFoundError:
            return False


def _path_exists_or_is_symlink(path: pathlib.Path) -> bool:
    return path.exists() or path.is_symlink()


async def _await_uninterruptible[T](
    coro: Coroutine[Any, Any, T],
) -> tuple[T, asyncio.CancelledError | None]:
    """Awaits `coro` to completion even if the current task is cancelled.

    Returns `(result, cancelled)` where `cancelled` is the last intercepted
    `asyncio.CancelledError`, or `None` if no cancellation arrived. Any non-cancel
    exception raised by `coro` propagates once `coro` completes.
    """
    task = asyncio.create_task(coro)
    cancelled: asyncio.CancelledError | None = None
    while True:
        try:
            return await asyncio.shield(task), cancelled
        except asyncio.CancelledError as exc:
            if task.cancelled():
                raise
            cancelled = exc


# Converts a database failure into the service's own error at the call, so the rollback
# handlers around each call see and re-raise the converted error unchanged.
async def _convert_database_errors[T](
    operation: str, coro: Coroutine[Any, Any, T]
) -> T:
    try:
        return await coro
    except BaseDatabaseError as exc:
        raise RepositoryDatabaseError(
            operation=operation, underlying_error=exc.message
        ) from exc


class RepositoryService:
    def __init__(
        self,
        repository_directory_path: pathlib.Path,
        repository_database: RepositoryDatabase,
        repository_name: RepositoryName,
        data_model: type[BaseModel] | None = None,
    ):
        self.repository_directory_path = repository_directory_path
        self.repository_name = repository_name
        self._repository_database = repository_database
        self._data_model = data_model
        self._lock = asyncio.Lock()
        self._resources: dict[str, RepositoryFile | RepositoryDirectory] = {}
        self._reserved_resource_ids: set[str] = set()
        # Several repository services run at once (one each for artifacts, assets and
        # payloads), so the logger is named for the repository it manages rather than for
        # the class, which would make all of them indistinguishable in the log.
        self._logger = logger.bind(
            logger_name=f"{self} ({self.repository_name})",
            logger_type=LoggerType.SERVICE_LOGGER,
        )

    def __str__(self) -> str:
        return "Repository Service"

    def __repr__(self) -> str:
        return (
            f"RepositoryService("
            f"repository_directory_path={self.repository_directory_path!r}, "
            f"repository_name={self.repository_name!r})"
        )

    async def load_repository_metadata(self, reconcile: bool = True) -> None:
        """Loads repository resource metadata from the SQL database.

        Replaces the current in-memory index with the validated records. When
        `reconcile` is `True` (default), records whose files or directories are missing
        from disk are warned about, dropped from the index, and deleted from SQL. When
        `reconcile` is `False`, the database is left untouched and missing-on-disk
        records remain in the loaded index with `exists_on_disk == False`. Validation
        or database failures leave the previous in-memory index untouched.

        Args:
            reconcile: Whether to drop and delete missing-on-disk records from SQL.

        Raises:
            RepositoryResourceDataSchemaError: If a persisted `data` field fails
                validation against the repository's `data_model`. Only raised when the
                repository was constructed with a `data_model`.
            RepositoryResourceFileSystemError: If a recorded resource path on disk
                cannot be inspected.
            RepositoryDatabaseError: If the database cannot be read.
        """
        async with self._lock:
            records = await _convert_database_errors(
                operation=f"read the {self.repository_name} repository metadata",
                coro=self._repository_database.get_all_resources(
                    repository=self.repository_name
                ),
            )

            # Attribute data-model failures to their resource, even if its bytes are gone.
            if self._data_model is not None:
                for record in records:
                    try:
                        self._data_model.model_validate(record.data)
                    except ValidationError as exc:
                        raise RepositoryResourceDataSchemaError(
                            repository=self.repository_name,
                            resource_id=str(record.resource_id),
                            validation_error_message=format_validation_error(exc),
                        ) from None

            # Stage the replacement so validation or inspection failures preserve the
            # live index.
            unsynced_resource_ids: list[uuid.UUID] = []
            hydrated: dict[str, RepositoryFile | RepositoryDirectory] = {}
            for record in records:
                resource_id_str = str(record.resource_id)
                # Storage paths use the resource ID, never the display name.
                resource_path = self.repository_directory_path / resource_id_str
                exists = await asyncio.to_thread(_stat_exists, resource_path)
                if not exists and reconcile:
                    unsynced_resource_ids.append(record.resource_id)
                    self._logger.warning(
                        "Dropping missing repository resource '{}' at '{}'",
                        resource_id_str,
                        resource_path,
                    )
                    continue

                resource_type = (
                    RepositoryDirectory if record.is_directory else RepositoryFile
                )
                hydrated[resource_id_str] = resource_type.from_record(
                    record=record, path=resource_path
                )

            self._resources = hydrated
            if unsynced_resource_ids:
                try:
                    await self._repository_database.delete_resources_by_resource_ids(
                        repository=self.repository_name,
                        resource_ids=unsynced_resource_ids,
                    )
                except Exception:
                    self._logger.exception(
                        "Failed to delete reconciled repository metadata for '{}'; "
                        "surviving resources remain available in memory",
                        self.repository_name,
                    )

    def reserve_resource_id(self) -> uuid.UUID:
        """Generates and reserves a resource ID to be claimed during resource creation.

        The reserved ID must be passed as `resource_id` to `create_file` or
        `create_directory`. This allows the caller to know the resource ID before the
        file or directory is created (e.g., to embed the ID in the file content).

        Returns:
            The reserved resource ID.
        """
        resource_id = uuid.uuid4()
        self._reserved_resource_ids.add(str(resource_id))
        return resource_id

    async def _create_resource[Resource: RepositoryFile | RepositoryDirectory](
        self,
        factory: Callable[[pathlib.Path], Resource],
        resource_id: str | uuid.UUID | None,
        move_source: pathlib.Path | None = None,
    ) -> Resource:
        async with self._lock:
            if resource_id is not None:
                resource_id_str = normalize_uuid(resource_id)
                if resource_id_str not in self._reserved_resource_ids:
                    raise ResourceIDReservationNotFoundError(
                        resource_id=resource_id_str
                    )
                unique_resource_id = uuid.UUID(resource_id_str)
            else:
                unique_resource_id = uuid.uuid4()
                resource_id_str = str(unique_resource_id)

            destination = self.repository_directory_path / resource_id_str
            # A previous failed rollback may have retained the only copy here.
            # Reject collisions before claiming the reservation or entering rollback so
            # we never move or delete a pre-existing destination this call did not place.
            if await asyncio.to_thread(_path_exists_or_is_symlink, destination):
                raise ResourceAlreadyExistsError(resource_id=resource_id_str)

            resolved_move_source = (
                move_source.absolute() if move_source is not None else None
            )
            self._reserved_resource_ids.discard(resource_id_str)
            resource: Resource | None = None
            persisted_in_db = False
            try:
                resource, cancelled = await _await_uninterruptible(
                    asyncio.to_thread(factory, destination)
                )
                if cancelled is not None:
                    raise cancelled

                resource.resource_id = unique_resource_id
                persisted, cancelled = await _await_uninterruptible(
                    _convert_database_errors(
                        operation=f"persist the {self.repository_name} resource metadata",
                        coro=self._repository_database.create_resource(
                            repository=self.repository_name,
                            record=resource.to_record(),
                        ),
                    )
                )
                persisted_in_db = True
                resource.data = persisted.data
                if cancelled is not None:
                    raise cancelled

                self._resources[resource_id_str] = resource
            except BaseException as exc:
                if persisted_in_db:
                    # Cancellation arrived during SQL persistence; undo the row before
                    # rolling back disk. If SQL undo fails, keep the resource registered
                    # so memory, SQL, and disk remain consistent.
                    try:
                        await _await_uninterruptible(
                            self._repository_database.delete_resource_by_resource_id(
                                repository=self.repository_name,
                                resource_id=unique_resource_id,
                            )
                        )
                    except Exception:
                        self._logger.exception(
                            "Failed to undo SQL metadata for cancelled resource '{}' "
                            "in '{}'; retaining the created resource",
                            resource_id_str,
                            self.repository_name,
                        )
                        if resource is not None:
                            self._resources[resource_id_str] = resource
                        raise exc from None
                self._resources.pop(resource_id_str, None)
                if resource_id is not None:
                    self._reserved_resource_ids.add(resource_id_str)
                await self._rollback_after_create_failure(
                    resource=resource,
                    destination=destination,
                    move_source=resolved_move_source,
                )
                raise
            return resource

    async def _rollback_after_create_failure(
        self,
        resource: RepositoryFile | RepositoryDirectory | None,
        destination: pathlib.Path,
        move_source: pathlib.Path | None,
    ) -> None:
        if resource is not None or move_source is not None:
            await _await_uninterruptible(
                asyncio.to_thread(
                    self._rollback_created_resource,
                    resource,
                    destination,
                    move_source,
                )
            )
        else:
            self._logger.warning(
                "Resource placement failed at '{}'; partial unindexed bytes may remain",
                destination,
            )

    def _rollback_created_resource(
        self,
        resource: RepositoryFile | RepositoryDirectory | None,
        destination: pathlib.Path,
        move_source: pathlib.Path | None,
    ) -> None:
        if move_source is not None:
            try:
                if not (destination.exists() or destination.is_symlink()):
                    return
                if move_source.exists() or move_source.is_symlink():
                    raise FileExistsError(f"Source path is occupied: {move_source}")
                shutil.move(str(destination), move_source)
            except Exception:
                self._logger.exception(
                    "Failed to move repository resource back from '{}' to '{}'; "
                    "retaining the repository destination to preserve its bytes",
                    destination,
                    move_source,
                )
            return

        if resource is None:
            # Placement may have failed partway through; no complete resource to undo.
            self._logger.warning(
                "Resource placement failed at '{}'; partial unindexed bytes may remain",
                destination,
            )
            return
        try:
            resource.delete()
        except RepositoryFileDoesNotExistError, RepositoryDirectoryDoesNotExistError:
            pass
        except Exception:
            self._logger.exception(
                "Failed to remove unindexed repository resource at '{}' during rollback",
                destination,
            )

    async def create_file(
        self,
        content: str | bytes | TextIO | BinaryIO,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryFile:
        """Creates and persists a new file resource in the repository.

        The file is stored on disk under its resource ID alone, with no extension.
        Metadata is persisted to SQL after creation. A failure removes the new record,
        restores an explicit reservation and attempts to delete the new bytes.
        Failed cleanup can leave unindexed bytes; crashes are not reconciled atomically.

        Args:
            content: The file content to write.
            name: A human-readable name for the file, recorded exactly as given and used
                as the name the resource is served and downloaded under. When `None`, the
                resource UUID is used as the name.
            description: An optional description for the file.
            resource_id: A previously reserved ID to assign to
                this resource. When `None`, a new ID is generated automatically.
            data: Optional additional metadata to associate with
                the file resource.

        Returns:
            The newly created repository file resource.

        Raises:
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If the destination is already occupied, such as
                by bytes retained after a failed rollback.
            RepositoryResourceFileSystemError: If the file cannot be written to disk.
            RepositoryDatabaseError: If the resource metadata cannot be persisted to SQL.
            UnicodeDecodeError: If `content` is a text stream carrying content that
                cannot be decoded. Left unwrapped as it describes the content the caller
                supplied rather than a failure of the repository itself.
            TypeError: If `data` is not JSON serializable.
        """
        return await self._create_resource(
            factory=lambda destination: RepositoryFile.create(
                path=destination,
                content=content,
                name=name if name else destination.name,
                description=description,
                data=data,
            ),
            resource_id=resource_id,
        )

    async def add_file(
        self,
        path: pathlib.Path | str,
        copy: bool = False,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryFile:
        """Registers an existing file on disk into the repository.

        Unlike `create_file`, no new file is written. The file at `path` is moved
        (or copied when `copy=True`) into the repository directory under its resource ID
        alone, with no extension, and registered as a resource. Metadata is persisted
        to SQL after registration. On failure, the record is omitted and an explicit
        reservation is restored. Copies are deleted on a best-effort basis; moves
        are moved back. If the source path is occupied or move-back fails, the bytes
        are retained in the repository and both paths are logged. Partial placement,
        failed cleanup and crashes can leave unindexed bytes.

        Args:
            path: Path to the existing file to register.
            copy: When `False` (default) the source file is moved into the
                repository. When `True` the source file is copied and the original
                is left in place.
            resource_id: A previously reserved ID to
                assign to this resource. When `None`, a new ID is generated.
            name: A human-readable name for the file, recorded exactly as given and used
                as the name the resource is served and downloaded under. Never affects
                how the file is stored on disk. When `None`, the original filename is
                used.
            description: An optional description for the file.
            data: Optional additional metadata to associate with
                the file resource.

        Returns:
            The newly registered repository file resource.

        Raises:
            ResourceIDReservationNotFoundError: If `resource_id` is provided but
                has no corresponding reservation.
            ResourceAlreadyExistsError: If the destination is already occupied, such as
                by bytes retained after a failed rollback.
            RepositoryResourceFileSystemError: If no file exists at `path`, or the file
                cannot be moved or copied into the repository.
            RepositoryDatabaseError: If the resource metadata cannot be persisted to SQL.
                Rollback is attempted before this error is propagated.
            TypeError: If `data` is not JSON serializable.
        """
        path = pathlib.Path(path)
        return await self._create_resource(
            factory=lambda destination: RepositoryFile.from_existing_path(
                source_path=path,
                path=destination,
                copy=copy,
                name=name,
                description=description,
                data=data,
            ),
            resource_id=resource_id,
            move_source=path if not copy else None,
        )

    async def create_directory(
        self,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryDirectory:
        """Creates and persists a new directory resource in the repository.

        How `content` is interpreted depends on its type. Raw bytes and open binary
        streams are treated as archive content and unpacked into the new directory using
        `archive_file_format`. A `str` or `pathlib.Path` is instead treated as a path to
        an existing source directory whose tree is copied into the new directory, and
        `archive_file_format` is ignored. Metadata is persisted to SQL after creation.
        A failure omits the record, restores an explicit reservation and attempts
        cleanup. Partial placement or failed cleanup can leave unindexed bytes;
        this is not a crash-consistent transaction.

        Args:
            content: Archive content to unpack into the directory (as raw bytes or an
                open binary stream), or a path to an existing source directory to copy
                in, or `None` to create an empty directory.
            archive_file_format: The archive format to use when unpacking `content`.
                Must be set when `content` is archive content. Ignored when `content` is
                a source directory path.
            resource_id: A previously reserved ID to assign to
                this resource. When `None`, a new ID is generated automatically.
            name: A human-readable name for the directory, recorded exactly as given and
                used as the name the resource is served and downloaded under. When
                `None`, the resource UUID is used as the name.
            description: An optional description for the directory.
            data: Optional additional metadata to associate with
                the directory resource.

        Returns:
            The newly created repository directory resource.

        Raises:
            ResourceIDReservationNotFoundError: If `resource_id` is provided but has no
                corresponding reservation.
            ResourceAlreadyExistsError: If the destination is already occupied, such as
                by bytes retained after a failed rollback.
            InvalidRepositoryDirectoryArchiveFileFormatError: If `content` is archive
                content that cannot be unpacked as `archive_file_format`, or if
                `archive_file_format` is not set.
            RepositoryResourceFileSystemError: If the directory cannot be created or the
                source directory or archive cannot be unpacked into it.
            RepositoryDatabaseError: If the resource metadata cannot be persisted to SQL.
            TypeError: If `data` is not JSON serializable.
        """
        return await self._create_resource(
            factory=lambda destination: RepositoryDirectory.create(
                path=destination,
                content=content,
                archive_file_format=archive_file_format,
                name=name if name else destination.name,
                description=description,
                data=data,
            ),
            resource_id=resource_id,
        )

    async def add_directory(
        self,
        path: pathlib.Path | str,
        copy: bool = False,
        resource_id: str | uuid.UUID | None = None,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryDirectory:
        """Registers an existing directory on disk into the repository.

        Unlike `create_directory`, no new directory content is created: the
        directory at `path` is moved (or copied when `copy=True`) into the
        repository directory under a UUID-based name and registered as a resource.
        When `copy=True`, a new directory is created on disk to hold the copy
        (via `shutil.copytree`) and the original at `path` is left in place; when
        `copy=False` (default), the source directory itself is relocated via
        `shutil.move`, and no copy is made. Metadata is persisted to SQL after
        registration. On failure, the record is omitted and an explicit reservation
        is restored. Copies are deleted on a best-effort basis; moves are moved back.
        If the source path is occupied or move-back fails, the bytes are retained in
        the repository and both paths are logged. Partial placement, failed cleanup
        and crashes can leave unindexed bytes.

        Args:
            path: Path to the existing directory to register.
            copy: When `False` (default) the source directory is moved into the
                repository. When `True` the source directory is copied and the original
                is left in place.
            resource_id: A previously reserved ID to
                assign to this resource. When `None`, a new ID is generated.
            name: A human-readable name for the directory. When
                `None`, the original directory name is used.
            description: An optional description for the directory.
            data: Optional additional metadata to associate with
                the directory resource.

        Returns:
            The newly registered repository directory resource.

        Raises:
            ResourceIDReservationNotFoundError: If `resource_id` is provided but
                has no corresponding reservation.
            ResourceAlreadyExistsError: If the destination is already occupied, such as
                by bytes retained after a failed rollback.
            RepositoryResourceFileSystemError: If no directory exists at `path`, or the
                directory or any file within it cannot be moved or copied into the
                repository.
            RepositoryDatabaseError: If the resource metadata cannot be persisted to SQL.
                Rollback is attempted before this error is propagated.
            TypeError: If `data` is not JSON serializable.
        """
        path = pathlib.Path(path)
        return await self._create_resource(
            factory=lambda destination: RepositoryDirectory.from_existing_path(
                source_path=path,
                path=destination,
                copy=copy,
                name=name,
                description=description,
                data=data,
            ),
            resource_id=resource_id,
            move_source=path if not copy else None,
        )

    async def update_resource_by_resource_id(
        self,
        resource_id: str | uuid.UUID,
        name: str | None = None,
        description: str | None = None,
        data: dict[str, JsonValue] | None = None,
    ) -> RepositoryFile | RepositoryDirectory:
        """Updates a repository resource's metadata.

        Metadata is persisted to SQL before mutating the live resource object so a
        database failure leaves the in-memory state untouched.

        Args:
            resource_id: The ID of the resource to update.
            name: A new human-readable name for the resource, recorded exactly as given
                and used as the name the resource is served and downloaded under. Nothing
                on disk is renamed. When `None`, the existing name is preserved.
            description: A new description for the resource. When `None`, the
                existing description is preserved.
            data: New additional metadata to associate with the resource. When `None`,
                the existing data is preserved.

        Returns:
            The updated repository resource.

        Raises:
            ResourceNotFoundError: If no resource with the given ID exists.
            RepositoryDatabaseError: If the updated metadata cannot be persisted to SQL.
            TypeError: If `data` is not JSON serializable.
        """
        async with self._lock:
            resource_id_str = normalize_uuid(resource_id)
            resource = self.get_resource_by_resource_id(resource_id_str)

            updated, cancelled = await _await_uninterruptible(
                _convert_database_errors(
                    operation=f"update the {self.repository_name} resource metadata",
                    coro=self._repository_database.update_resource_by_resource_id(
                        repository=self.repository_name,
                        resource_id=uuid.UUID(resource_id_str),
                        name=name,
                        description=description,
                        data=data,
                    ),
                )
            )
            if updated is None:
                self._resources.pop(resource_id_str, None)
                if cancelled is not None:
                    raise cancelled
                raise ResourceNotFoundError(resource_id=resource_id_str)

            resource.name = updated.name
            resource.description = updated.description
            resource.data = updated.data
            if cancelled is not None:
                raise cancelled
            return resource

    async def delete_resource_by_resource_id(
        self,
        resource_id: str | uuid.UUID,
    ) -> None:
        """Deletes a repository resource from disk and removes it from SQL and memory.

        Deleted bytes cannot be rolled back: a failed database delete leaves the
        resource deregistered in memory and a stale SQL row that the next load with
        `reconcile=True` reconciles. A failed directory deletion may leave partially
        deleted contents. This is not a crash-consistent transaction.

        A resource whose file or directory is already missing from the repository
        directory is deleted successfully rather than reported as an error. The caller
        asked for the resource not to exist and it does not, so deregistration is all
        that is left to do.

        Args:
            resource_id: The ID of the resource to delete.

        Raises:
            ResourceNotFoundError: If no resource with the given ID exists.
            RepositoryResourceFileSystemError: If the resource cannot be removed from disk.
            RepositoryDatabaseError: If the SQL row cannot be deleted.
        """
        async with self._lock:
            resource_id_str = normalize_uuid(resource_id)
            resource = self.get_resource_by_resource_id(resource_id_str)

            # Missing bytes already satisfy deletion; remove their stale record too.
            cancelled: asyncio.CancelledError | None = None
            try:
                _, cancelled = await _await_uninterruptible(
                    asyncio.to_thread(resource.delete)
                )
            except (
                RepositoryFileDoesNotExistError,
                RepositoryDirectoryDoesNotExistError,
            ):
                self._logger.warning(
                    "Deregistered the repository resource '{}' whose {} was already missing "
                    "from the repository directory. The repository metadata was out of sync "
                    "with the contents of the directory on disk.",
                    resource_id_str,
                    "directory" if resource.is_directory else "file",
                )

            del self._resources[resource_id_str]

            try:
                _, db_cancelled = await _await_uninterruptible(
                    _convert_database_errors(
                        operation=f"delete the {self.repository_name} resource metadata",
                        coro=self._repository_database.delete_resource_by_resource_id(
                            repository=self.repository_name,
                            resource_id=uuid.UUID(resource_id_str),
                        ),
                    )
                )
            except Exception:
                self._logger.exception(
                    "Resource '{}' was deleted from disk but its SQL metadata in '{}' "
                    "could not be removed; the next load will reconcile its missing bytes",
                    resource_id_str,
                    self.repository_name,
                )
                raise

            if db_cancelled is not None:
                raise db_cancelled
            if cancelled is not None:
                raise cancelled

    def get_all_resources(
        self,
    ) -> list[RepositoryFile | RepositoryDirectory]:
        """Returns all resources currently tracked by the repository service.

        Returns:
            A snapshot list of live repository resources, empty if none exist.
            Their fields and on-disk contents may change concurrently after return.
        """
        return list(self._resources.values())

    def get_resource_by_resource_id(
        self,
        resource_id: str | uuid.UUID,
    ) -> RepositoryFile | RepositoryDirectory:
        """Returns a repository resource by its ID.

        Args:
            resource_id: The ID of the resource to retrieve.

        Returns:
            The live repository resource. Its fields and on-disk contents may change
            concurrently after return.

        Raises:
            ResourceNotFoundError: If no resource with the given ID exists.
        """
        resource_id_str = normalize_uuid(resource_id)
        try:
            return self._resources[resource_id_str]
        except KeyError:
            raise ResourceNotFoundError(resource_id=resource_id_str) from None
