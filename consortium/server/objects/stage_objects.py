import asyncio
import copy
import functools
import os
import pathlib
import tempfile
import threading
import uuid
import weakref
import zipfile
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, auto
from types import TracebackType
from typing import TYPE_CHECKING, BinaryIO, Self

from pydantic import JsonValue

from consortium.api.models.enums import StageSourceType, StageStatus
from consortium.framework.agents._resource_limits import SPOOL_TO_DISK_ABOVE
from consortium.framework.agents.agent_message_models import Payload
from consortium.framework.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.framework.objects.stage_objects import (
    StageDeliveryProtocol,
    StageProtocol,
)
from consortium.server.utils.filesystem_utils import wrap_filesystem_errors

if TYPE_CHECKING:
    from consortium.server.services.assets_service import AssetsService
    from consortium.server.services.payloads_service import PayloadsService

_DEFAULT_CHUNK_SIZE = 64 * 1024
_RESOURCE_MISSING_ERRORS = (FileNotFoundError, NotADirectoryError)
_wrap_filesystem_errors = functools.partial(
    wrap_filesystem_errors,
    RepositoryResourceFileSystemError,
)


def _close_quietly(fileobj: tempfile.SpooledTemporaryFile) -> None:
    try:
        fileobj.close()
    except OSError:
        pass


def _is_link(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or entry.is_junction()


def _open_binary_file(path: pathlib.Path) -> BinaryIO:
    with _wrap_filesystem_errors(operation="open the staged file", path=path):
        return open(path, "rb")


def sanitize_stage_filename(name: str, resource_id: uuid.UUID) -> str:
    # Strip any path components using Windows path semantics so both `/` and `\` are
    # handled consistently regardless of the server's host OS.
    download_name = pathlib.PureWindowsPath(name).name
    if download_name in ("", ".", ".."):
        return str(resource_id)
    return download_name


def stat_stage_file_size(path: pathlib.Path) -> int:
    # Missing-resource errors pass through so StagingService maps them to
    # StageResourceMissingError; all other filesystem errors convert here.
    try:
        return path.stat().st_size
    except _RESOURCE_MISSING_ERRORS:
        raise
    except OSError as exc:
        raise RepositoryResourceFileSystemError(
            operation="stat the staged file",
            path=str(path),
            underlying_error=f"{type(exc).__name__}: {exc}",
        ) from exc


def pack_directory_to_spool(
    directory_path: pathlib.Path,
) -> tuple[tempfile.SpooledTemporaryFile, int]:
    # Pack into a SpooledTemporaryFile off the event loop. Symlinks and junctions are
    # skipped (matching RepositoryDirectory._walk_entries) so links inside a repository
    # directory can never pull host files into a staged archive.
    spool = tempfile.SpooledTemporaryFile(max_size=SPOOL_TO_DISK_ABOVE)
    try:
        try:
            with zipfile.ZipFile(
                spool,
                mode="w",
                compression=zipfile.ZIP_DEFLATED,
                strict_timestamps=False,
            ) as archive:
                stack = [directory_path]
                while stack:
                    current_dir = stack.pop()
                    with os.scandir(current_dir) as entries:
                        sorted_entries = sorted(entries, key=lambda entry: entry.name)
                    for entry in sorted_entries:
                        if _is_link(entry=entry):
                            continue
                        entry_path = pathlib.Path(entry.path)
                        arcname = entry_path.relative_to(directory_path)
                        if entry.is_dir(follow_symlinks=False):
                            archive.write(entry_path, arcname=arcname)
                            stack.append(entry_path)
                        elif entry.is_file(follow_symlinks=False):
                            archive.write(entry_path, arcname=arcname)
            size = spool.tell()
            spool.seek(0)
            return spool, size
        except _RESOURCE_MISSING_ERRORS:
            raise
        except OSError as exc:
            raise RepositoryResourceFileSystemError(
                operation="archive the staged directory",
                path=str(directory_path),
                underlying_error=f"{type(exc).__name__}: {exc}",
            ) from exc
    except BaseException:
        _close_quietly(fileobj=spool)
        raise


# Why a stage refuses a download.
class StageRefusal(Enum):
    DISABLED = auto()
    EXHAUSTED = auto()
    LISTENER_NOT_ALLOWED = auto()


# A stored stage, detached from the database.
@dataclass(frozen=True, slots=True)
class StageRecord:
    stage_id: uuid.UUID
    source_type: StageSourceType
    resource_id: uuid.UUID
    key: str | None
    name: str
    description: str
    allowed_listener_ids: frozenset[uuid.UUID] | None
    max_downloads: int | None
    enabled: bool
    download_count: int
    # Goes up with each reset of `download_count`, so that a delivery reserved before
    # one is not given back after it.
    reset_generation: int
    stage_data: dict[str, JsonValue]
    datetime_created: datetime
    datetime_last_served: datetime | None

    # The one place that decides whether a download is allowed. The order matters: it
    # picks the error a caller gets.
    def refusal(self, listener_id: uuid.UUID | None) -> StageRefusal | None:
        if not self.enabled:
            return StageRefusal.DISABLED
        if self.max_downloads is not None and self.download_count >= self.max_downloads:
            return StageRefusal.EXHAUSTED
        if (
            self.allowed_listener_ids is not None
            and listener_id not in self.allowed_listener_ids
        ):
            return StageRefusal.LISTENER_NOT_ALLOWED
        return None


class Stage(StageProtocol):
    def __init__(
        self,
        record: StageRecord,
        payloads_service: PayloadsService,
        assets_service: AssetsService,
    ) -> None:
        self._record = record
        self._payloads_service = payloads_service
        self._assets_service = assets_service
        self.stage_id: uuid.UUID = record.stage_id
        self.key: str | None = record.key
        self.name: str = record.name
        self.description: str = record.description
        self.source_type: StageSourceType = record.source_type
        self.resource_id: uuid.UUID = record.resource_id
        self.allowed_listener_ids: frozenset[uuid.UUID] | None = (
            record.allowed_listener_ids
        )
        self.max_downloads: int | None = record.max_downloads
        self.download_count: int = record.download_count
        self.enabled: bool = record.enabled
        self.datetime_created: datetime = record.datetime_created
        self.datetime_last_served: datetime | None = record.datetime_last_served
        self.stage_data: dict[str, JsonValue] = record.stage_data

    def __str__(self) -> str:
        return f"'{self.name}' ({self.stage_id})"

    def __repr__(self) -> str:
        return (
            f"Stage("
            f"stage_id={self.stage_id!r}, "
            f"key={self.key!r}, "
            f"name={self.name!r}, "
            f"source_type={self.source_type!r}, "
            f"resource_id={self.resource_id!r}, "
            f"status={self.status!r}"
            f")"
        )

    @property
    def status(self) -> StageStatus:
        resource_service = (
            self._payloads_service
            if self.source_type is StageSourceType.PAYLOAD
            else self._assets_service
        )
        resource = resource_service.find(resource_id=self.resource_id)
        # First, because enabling the stage or resetting its count does not bring the
        # resource back.
        if resource is None or not resource.exists_on_disk:
            return StageStatus.RESOURCE_MISSING
        # Which listener asks is no part of the status.
        match self._record.refusal(listener_id=None):
            case StageRefusal.DISABLED:
                return StageStatus.DISABLED
            case StageRefusal.EXHAUSTED:
                return StageStatus.EXHAUSTED
            case _:
                return StageStatus.ACTIVE

    def to_json(self) -> dict[str, JsonValue]:
        allowed_listener_ids: list[JsonValue] | None = (
            [str(listener_id) for listener_id in sorted(self.allowed_listener_ids)]
            if self.allowed_listener_ids is not None
            else None
        )
        return {
            "stage_id": str(self.stage_id),
            "key": self.key,
            "name": self.name,
            "description": self.description,
            "source_type": str(self.source_type),
            "resource_id": str(self.resource_id),
            "allowed_listener_ids": allowed_listener_ids,
            "max_downloads": self.max_downloads,
            "download_count": self.download_count,
            "enabled": self.enabled,
            "status": str(self.status),
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_last_served": (
                self.datetime_last_served.isoformat()
                if self.datetime_last_served is not None
                else None
            ),
            "stage_data": copy.deepcopy(self.stage_data),
        }


class StageDelivery(StageDeliveryProtocol):
    def __init__(
        self,
        stage_id: uuid.UUID,
        key: str | None,
        source_type: StageSourceType,
        resource_id: uuid.UUID,
        size: int,
        filename: str,
        content_type: str,
        is_archive: bool,
        file_path: pathlib.Path | None = None,
        spool: tempfile.SpooledTemporaryFile | None = None,
    ) -> None:
        if (file_path is None) == (spool is None):
            raise ValueError(
                "StageDelivery must be backed by exactly one of file_path or spool."
            )
        self.stage_id = stage_id
        self.key = key
        self.source_type = source_type
        self.resource_id = resource_id
        self.size = size
        self.filename = filename
        self.content_type = content_type
        self.is_archive = is_archive

        self._file_path = file_path
        self._spool = spool
        # `_state_lock` guards only fast in-memory state transitions so `close()` never
        # blocks the event loop waiting on a worker thread's disk read. `_io_lock`
        # serializes seek+read on the shared spool across concurrent worker threads.
        self._state_lock = threading.Lock()
        self._io_lock = threading.Lock()
        self._active_readers = 0
        self._closed = False
        self._finalizer = (
            weakref.finalize(self, _close_quietly, spool) if spool is not None else None
        )

    def _require_open(self) -> None:
        if self._closed:
            raise ValueError("Cannot read from a closed StageDelivery.")

    def _acquire_spool_for_read(self) -> tempfile.SpooledTemporaryFile:
        with self._state_lock:
            self._require_open()
            assert self._spool is not None
            self._active_readers += 1
            return self._spool

    def _release_spool_after_read(self) -> None:
        finalizer = None
        with self._state_lock:
            self._active_readers -= 1
            if self._closed and self._active_readers == 0:
                finalizer = self._finalizer
                self._finalizer = None
                self._spool = None
        if finalizer is not None:
            finalizer()

    def _read_spool_fully(self) -> bytes:
        spool = self._acquire_spool_for_read()
        try:
            with self._io_lock:
                spool.seek(0)
                return spool.read()
        finally:
            self._release_spool_after_read()

    def _read_spool_at(self, offset: int, size: int) -> bytes:
        spool = self._acquire_spool_for_read()
        try:
            with self._io_lock:
                spool.seek(offset)
                return spool.read(size)
        finally:
            self._release_spool_after_read()

    def _read_file_fully(self) -> bytes:
        self._require_open()
        assert self._file_path is not None
        with _wrap_filesystem_errors(
            operation="read the staged file", path=self._file_path
        ):
            return self._file_path.read_bytes()

    async def read(self) -> bytes:
        self._require_open()
        if self._file_path is not None:
            return await asyncio.to_thread(self._read_file_fully)
        return await asyncio.to_thread(self._read_spool_fully)

    def __aiter__(self) -> AsyncIterator[bytes]:
        return self._stream()

    async def _stream(self) -> AsyncIterator[bytes]:
        self._require_open()
        if self._file_path is not None:
            path = self._file_path
            fileobj = await asyncio.to_thread(_open_binary_file, path)
            try:
                while True:
                    self._require_open()
                    with _wrap_filesystem_errors(
                        operation="read the staged file", path=path
                    ):
                        chunk = await asyncio.to_thread(
                            fileobj.read, _DEFAULT_CHUNK_SIZE
                        )
                    if not chunk:
                        break
                    yield chunk
            finally:
                await asyncio.to_thread(fileobj.close)
            return

        offset = 0
        while True:
            chunk = await asyncio.to_thread(
                self._read_spool_at, offset, _DEFAULT_CHUNK_SIZE
            )
            if not chunk:
                break
            offset += len(chunk)
            yield chunk

    async def to_payload(self) -> Payload:
        self._require_open()
        if self._file_path is not None:
            with _wrap_filesystem_errors(
                operation="read the staged file into a payload",
                path=self._file_path,
            ):
                return await Payload.from_file(
                    path=self._file_path,
                    filename=self.filename,
                    content_type=self.content_type,
                )
        return await Payload.from_async_iterable(
            source=self,
            filename=self.filename,
            content_type=self.content_type,
        )

    def close(self) -> None:
        finalizer = None
        with self._state_lock:
            if self._closed:
                return
            self._closed = True
            if self._active_readers == 0:
                finalizer = self._finalizer
                self._finalizer = None
                self._spool = None
        if finalizer is not None:
            finalizer()

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
