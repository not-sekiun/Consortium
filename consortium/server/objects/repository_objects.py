import copy
import functools
import hashlib
import io
import lzma
import ntpath
import os
import pathlib
import shutil
import tarfile
import tempfile
import uuid
import zipfile
import zlib
from collections import deque
from collections.abc import Generator
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import BinaryIO, Literal, Self, TextIO

from loguru import logger
from pydantic import JsonValue

from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.utils import utc_now
from consortium.framework.object_exceptions.repository_object_exceptions import (
    InvalidRepositoryDirectoryArchiveFileFormatError,
    RepositoryDirectoryAlreadyExistsError,
    RepositoryDirectoryDoesNotExistError,
    RepositoryFileAlreadyExistsError,
    RepositoryFileDoesNotExistError,
    RepositoryResourceFileSystemError,
)
from consortium.server.utils.filesystem_utils import (
    rmtree_clearing_readonly,
    unlink_clearing_readonly,
    wrap_filesystem_errors,
)

_logger = logger.bind(logger_name="Repository", logger_type=LoggerType.SERVICE_LOGGER)


@dataclass(frozen=True)
class RepositoryResourceRecord:
    """Durable metadata record for a repository resource stored in SQL.

    Resource bytes live on disk; this record carries only the metadata that survives
    restart and hydrates a live `RepositoryFile` or `RepositoryDirectory`.
    """

    resource_id: uuid.UUID
    name: str
    description: str
    datetime_created: datetime
    is_directory: bool
    data: dict[str, JsonValue]


_DEFAULT_CHUNK_SIZE = 64000  # 64 KB, mimics shutil.copyfileobj default chunk size
_MAX_NAMES_IN_ERROR = 10


# A repository resource, or an asset, artifact or payload that wraps one, also has `read`.
# It takes no size though, so reading it in chunks would return the whole file forever.
def _is_file_object(content: object) -> bool:
    return hasattr(content, "read") and not hasattr(content, "resource_id")


# The errors that mean "this resource is not on disk". Checking existence and then
# acting on the result cannot be made atomic, so a resource removed in between surfaces
# as one of these. That is the same condition the existence check itself tests for, so
# the read-only accessors below report it the way they already report a missing
# resource, as `None`, instead of raising on a race they can answer.
_RESOURCE_MISSING_ERRORS = (FileNotFoundError, NotADirectoryError)


def _filesystem_error(
    operation: str, path: pathlib.Path | str, exc: OSError
) -> RepositoryResourceFileSystemError:
    return RepositoryResourceFileSystemError(
        operation=operation,
        path=str(path),
        underlying_error=f"{type(exc).__name__}: {exc}",
    )


# Every filesystem fault touching a file or directory's own bytes is reported as
# `RepositoryResourceFileSystemError`, so the error type is bound once here rather than
# repeated at each call site. One type rather than several is deliberate: a caller cannot
# act differently on a missing path than it can on a full disk, since both mean the
# operation did not happen and the file is unchanged. The specific failure is carried in
# the error's `message` and `detail`. The default caught set (`OSError` only) is also
# deliberate: `RepositoryFile.read` can raise `UnicodeDecodeError` for a text stream the
# caller supplied, which stays unwrapped because it describes that content rather than a
# failure of the file itself.
_wrap_filesystem_errors = functools.partial(
    wrap_filesystem_errors,
    RepositoryResourceFileSystemError,
)


def _stat_or_none(path: pathlib.Path, operation: str) -> os.stat_result | None:
    # Replaces the check-then-stat pattern these accessors used to use. `stat()` is
    # itself the existence check, so this is both one syscall rather than two and free of
    # the window between them.
    try:
        return path.stat()
    except _RESOURCE_MISSING_ERRORS:
        return None
    except OSError as exc:
        raise _filesystem_error(operation=operation, path=path, exc=exc) from exc


# A link in a directory is never followed: it can lead back to a directory that contains it.
# Its size is not counted, and its checksum is that of the path it points to.
def _is_link(entry: os.DirEntry) -> bool:
    return entry.is_symlink() or entry.is_junction()


# What Python raises for an archive that is damaged, encrypted or of another format, or
# that has a member outside the archive.
_ARCHIVE_ERRORS = (
    EOFError,
    RuntimeError,
    ValueError,
    lzma.LZMAError,
    tarfile.TarError,
    zipfile.BadZipFile,
    zlib.error,
)


def _unpack_archive(
    archive: pathlib.Path, archive_file_format: str | None, directory: pathlib.Path
) -> None:
    try:
        if archive_file_format == "zip":
            _check_zip_members_are_inside(archive=archive)
        if os.name == "nt":
            _check_windows_can_store_members(
                archive=archive, archive_file_format=archive_file_format
            )
        shutil.unpack_archive(
            filename=archive,
            extract_dir=directory,
            format=archive_file_format,
            # Pinned instead of inheriting the interpreter's default, which depends on
            # its version. The unpacker for zip archives takes no filter.
            **({} if archive_file_format == "zip" else {"filter": "data"}),
        )
    except (OSError, *_ARCHIVE_ERRORS) as exc:
        # An `OSError` about the content of an archive has no error number.
        if isinstance(exc, OSError) and exc.errno is not None:
            raise
        raise InvalidRepositoryDirectoryArchiveFileFormatError(
            reason=(
                f"It is not a valid archive in the format '{archive_file_format}', is "
                f"encrypted, or has members that would be unpacked outside of the "
                f"directory."
            )
        ) from None


# Unpacking leaves these out of a zip archive without an error, and refuses them in a tar
# archive.
def _check_zip_members_are_inside(archive: pathlib.Path) -> None:
    with zipfile.ZipFile(archive) as zip_file:
        paths = [pathlib.PurePosixPath(name) for name in zip_file.namelist()]
    outside = [str(path) for path in paths if path.is_absolute() or ".." in path.parts]
    if outside:
        raise InvalidRepositoryDirectoryArchiveFileFormatError(
            reason=(
                f"These members would be unpacked outside of the directory: "
                f"{_format_member_names(members=outside)}."
            )
        )


def _format_member_names(members: list[str]) -> str:
    names = ", ".join(repr(member) for member in members[:_MAX_NAMES_IN_ERROR])
    if len(members) > _MAX_NAMES_IN_ERROR:
        names += f" and {len(members) - _MAX_NAMES_IN_ERROR} more"
    return names


# Windows cannot store some names that other systems can. Unpacking would leave those
# members out, or overwrite one with another, without an error.
def _check_windows_can_store_members(
    archive: pathlib.Path, archive_file_format: str | None
) -> None:
    if archive_file_format == "zip":
        with zipfile.ZipFile(archive) as zip_file:
            members = zip_file.namelist()
    else:
        with tarfile.open(archive) as tar_file:
            members = tar_file.getnames()

    first_spellings: dict[str, str] = {}
    refused = [
        member
        for member in members
        # `./` keeps a name such as `a:b` from being read as a path on drive `a:`.
        if ntpath.isreserved(f"./{member}")
        or first_spellings.setdefault(ntpath.normcase(member), member) != member
    ]
    if refused:
        raise InvalidRepositoryDirectoryArchiveFileFormatError(
            reason=(
                f"The server runs on Windows, which cannot store these names, or not "
                f"next to a name that differs only in case: "
                f"{_format_member_names(members=refused)}."
            )
        )


class RepositoryFile:
    def __init__(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
        *,
        resource_id: uuid.UUID | None = None,
        datetime_created: datetime | None = None,
    ):
        if isinstance(path, str):
            path = pathlib.Path(path)

        self.resource_id = resource_id if resource_id is not None else uuid.uuid4()
        self.name = name if name else str(self.resource_id)
        self.description = description
        self.path = path
        self.datetime_created = (
            datetime_created if datetime_created is not None else utc_now()
        )
        self.is_directory = False
        self.data = data if data is not None else {}

        # Store the cached MD5 checksum and the (size, mtime) fingerprint it was
        # computed from. Both start as `None` so the first `compute_md5_checksum()`
        # call actually hashes the file instead of mistaking an unpopulated cache for
        # a valid cache hit.
        self._cached_md5_checksum = None
        self._cached_modified_fingerprint = None

    def __str__(self) -> str:
        return f"'{self.name}' ({self.resource_id})"

    def __repr__(self) -> str:
        return (
            f"RepositoryFile("
            f"path={self.path!r}, "
            f"name={self.name!r}, "
            f"description={self.description!r}, "
            f"data={self.data!r}"
            f")"
        )

    @property
    def exists_on_disk(self) -> bool:
        return self.path.exists()

    @property
    def size(self) -> int | None:
        # The size of the file is denoted as `None` rather than `0` to indicate that the
        # file is not written to disk yet.
        stat_result = _stat_or_none(self.path, operation="read the size of the file")
        return stat_result.st_size if stat_result is not None else None

    @property
    def datetime_modified(self) -> datetime | None:
        stat_result = _stat_or_none(
            self.path, operation="read the modification time of the file"
        )
        if stat_result is None:
            return None
        return datetime.fromtimestamp(stat_result.st_mtime, UTC)

    def compute_md5_checksum(self, force_checksum_refresh: bool = False) -> str | None:
        current_fingerprint = (self.size, self.datetime_modified)
        if (
            self._cached_modified_fingerprint is not None
            and current_fingerprint == self._cached_modified_fingerprint
            and not force_checksum_refresh
        ):
            return self._cached_md5_checksum

        try:
            with self.path.open(mode="rb") as file:
                md5_hash = hashlib.md5()
                while chunk := file.read(_DEFAULT_CHUNK_SIZE):
                    md5_hash.update(chunk)
        except _RESOURCE_MISSING_ERRORS:
            # A file with no content on disk has no checksum, which is the same answer
            # this gave before the read was attempted at all.
            self._cached_md5_checksum = None
            self._cached_modified_fingerprint = current_fingerprint
            return None
        except OSError as exc:
            raise _filesystem_error(
                operation="read the file to compute its checksum",
                path=self.path,
                exc=exc,
            ) from exc

        self._cached_md5_checksum = md5_hash.hexdigest()
        self._cached_modified_fingerprint = current_fingerprint
        return self._cached_md5_checksum

    @classmethod
    def from_record(cls, record: RepositoryResourceRecord, path: pathlib.Path) -> Self:
        """Rebuilds the file resource that `record` describes, stored at `path`.

        Raises:
            ValueError: If `record` does not describe a file.
        """
        if record.is_directory:
            raise ValueError(
                f"Repository resource '{record.resource_id}' is not a file."
            )
        return cls(
            path=path,
            name=record.name,
            description=record.description,
            data=record.data,
            resource_id=record.resource_id,
            datetime_created=record.datetime_created,
        )

    def to_record(self) -> RepositoryResourceRecord:
        """Returns the metadata to persist for this resource."""
        return RepositoryResourceRecord(
            resource_id=self.resource_id,
            name=self.name,
            description=self.description,
            datetime_created=self.datetime_created,
            is_directory=self.is_directory,
            data=self.data,
        )

    @classmethod
    def create(
        cls,
        path: pathlib.Path | str,
        content: str | bytes | TextIO | BinaryIO | None = None,
        encoding: str = "utf-8",
        exist_ok: bool = False,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ):
        if isinstance(path, str):
            path = pathlib.Path(path)

        if path.exists() and not exist_ok:
            raise RepositoryFileAlreadyExistsError(repository_file_str=str(path))

        # Checked before anything touches the disk so an unsupported type cannot leave a
        # file or freshly created parent directories behind. Only `None` means "no
        # content": every other unsupported type used to fall through to `touch()` and
        # produce a silently empty file, so a caller passing something this cannot write
        # (a generator, for instance) got an empty file and no error.
        if content is not None and not (
            _is_file_object(content) or isinstance(content, str | bytes)
        ):
            raise TypeError(
                "content must be str, bytes, a readable file object or None, not "
                f"{type(content).__name__}"
            )

        # Text is stored as given: without `newline=""`, Windows would write every line
        # ending as `\r\n`, which breaks a shell script, for example.
        with _wrap_filesystem_errors(operation="create the file", path=path):
            path.parent.mkdir(parents=True, exist_ok=True)

            if content is None:
                path.touch()
            elif hasattr(content, "read"):
                first_chunk = content.read(_DEFAULT_CHUNK_SIZE)
                is_binary = isinstance(first_chunk, bytes)
                mode = "wb" if is_binary else "w"
                enc = None if is_binary else encoding
                newline = None if is_binary else ""
                with path.open(mode=mode, encoding=enc, newline=newline) as file:
                    if first_chunk:
                        file.write(first_chunk)
                    while chunk := content.read(_DEFAULT_CHUNK_SIZE):
                        file.write(chunk)
            elif isinstance(content, bytes):
                with path.open(mode="wb") as file:
                    file.write(content)
            else:
                # `content` is a `str`, the only remaining option the check above lets
                # through.
                with path.open(mode="w", encoding=encoding, newline="") as file:
                    file.write(content)

        return cls(path=path, name=name, description=description, data=data)

    @classmethod
    def from_existing_path(
        cls,
        source_path: pathlib.Path | str,
        path: pathlib.Path | str,
        copy: bool = False,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ):
        # Takes a file that already exists at `source_path` and puts it at `path`, as
        # opposed to `create`, which writes new content there. As with `create`, `path` is
        # where this file comes to live: what a caller does with the resulting object is
        # its own concern and not described here. A source that is missing surfaces from
        # the move or copy itself rather than from a preceding existence check, so the
        # window between checking and acting is not left open.
        if isinstance(source_path, str):
            source_path = pathlib.Path(source_path)
        if isinstance(path, str):
            path = pathlib.Path(path)

        # The failing path is reported as the source, which is what the caller named and
        # what these operations usually fail on. When the destination is at fault instead,
        # the `OSError` carries it in its own message and reaches the caller through
        # `underlying_error`.
        with _wrap_filesystem_errors(
            operation="copy the file" if copy else "move the file",
            path=source_path,
        ):
            # Moving takes either kind.
            if source_path.is_dir():
                raise IsADirectoryError("The path is a directory.")
            if copy:
                shutil.copy2(str(source_path), path)
            else:
                shutil.move(str(source_path), path)

        return cls(
            path=path,
            name=name if name else source_path.name,
            description=description,
            data=data,
        )

    def read(
        self,
        binary: bool = False,
        encoding: str = "utf-8",
        chunk_size: int | None = None,
    ) -> str | bytes | Generator[str | bytes]:
        # Checked up front so a missing file is reported when this method is called rather
        # than when a returned generator is first iterated. The opens below report the
        # same condition again for a file removed after this check: the two together mean
        # the answer is the same whether or not the read lost that race, where relying on
        # this check alone would let the raced case surface as a filesystem error.
        if not self.exists_on_disk:
            raise RepositoryFileDoesNotExistError(repository_file_str=str(self))

        mode = "rb" if binary else "r"
        encoding = None if binary else encoding
        newline = None if binary else ""

        if chunk_size is not None:
            # Rebind `chunk_size` to `size` so type checker won't complain about it
            # being nullable
            size = chunk_size

            def chunk_iterator():
                # The wrapping lives inside the generator body rather than around the
                # call that builds it, because the file is not opened until the first
                # chunk is pulled. Wrapping the enclosing method would leave the open and
                # every subsequent read unguarded.
                with _wrap_filesystem_errors(operation="read the file", path=self.path):
                    try:
                        with self.path.open(
                            mode=mode, encoding=encoding, newline=newline
                        ) as file:
                            while chunk := file.read(size):
                                yield chunk
                    except _RESOURCE_MISSING_ERRORS:
                        raise RepositoryFileDoesNotExistError(
                            repository_file_str=str(self)
                        ) from None

            return chunk_iterator()
        else:
            with _wrap_filesystem_errors(operation="read the file", path=self.path):
                try:
                    with self.path.open(
                        mode=mode, encoding=encoding, newline=newline
                    ) as file:
                        return file.read()
                except _RESOURCE_MISSING_ERRORS:
                    raise RepositoryFileDoesNotExistError(
                        repository_file_str=str(self)
                    ) from None

    def write(
        self,
        data: str | bytes,
        binary: bool = False,
        append: bool = False,
        encoding: str = "utf-8",
    ) -> int:
        if binary:
            mode = "ab" if append else "wb"
        else:
            mode = "a" if append else "w"
        encoding = None if isinstance(data, bytes) else encoding
        newline = None if binary else ""

        with _wrap_filesystem_errors(operation="write to the file", path=self.path):
            with self.path.open(mode=mode, encoding=encoding, newline=newline) as file:
                return file.write(data)

    def delete(self):
        # The missing case is reported from the unlink itself rather than from a preceding
        # existence check, so that a file removed between the two cannot surface as a
        # filesystem error. Callers key on this type to tolerate an already deleted
        # resource, and a check-then-act pair would drop them into the wrong branch
        # exactly when the resource is being removed concurrently.
        with _wrap_filesystem_errors(operation="delete the file", path=self.path):
            try:
                unlink_clearing_readonly(path=self.path)
            except _RESOURCE_MISSING_ERRORS:
                raise RepositoryFileDoesNotExistError(
                    repository_file_str=str(self)
                ) from None

    def to_json(
        self, include_checksum: bool = False, force_checksum_refresh: bool = False
    ) -> dict[str, JsonValue]:
        dt_modified = self.datetime_modified

        return {
            "resource_id": str(self.resource_id),
            "name": self.name,
            "description": self.description,
            "size": self.size,
            "exists_on_disk": self.exists_on_disk,
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_modified": dt_modified.isoformat()
            if dt_modified is not None
            else None,
            "is_directory": self.is_directory,
            "md5_checksum": self.compute_md5_checksum(
                force_checksum_refresh=force_checksum_refresh
            )
            if include_checksum
            else None,
            "data": copy.deepcopy(self.data),
        }


class RepositoryDirectory:
    def __init__(
        self,
        path: pathlib.Path | str,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
        *,
        resource_id: uuid.UUID | None = None,
        datetime_created: datetime | None = None,
    ):
        if isinstance(path, str):
            path = pathlib.Path(path)

        self.resource_id = resource_id if resource_id is not None else uuid.uuid4()
        self.name = name if name else str(self.resource_id)
        self.description = description
        self.path = path
        self.datetime_created = (
            datetime_created if datetime_created is not None else utc_now()
        )
        self.is_directory = True
        self.data = data if data is not None else {}

        # Per-file cache: relative_path: (size, mtime, md5_hex). Lets a recompute
        # skip re-reading any file whose (size, mtime) hasn't changed, instead of
        # re-hashing the whole tree's content on every single call.
        self._file_hash_cache: dict[str, tuple[int, float, str]] = {}
        self._cached_md5_checksum = None

    def __str__(self) -> str:
        return f"'{self.name}' ({self.resource_id})"

    def __repr__(self) -> str:
        return (
            f"RepositoryDirectory("
            f"path={self.path!r}, "
            f"name={self.name!r}, "
            f"description={self.description!r}"
            f"data={self.data!r}"
            f")"
        )

    @staticmethod
    def _hash_file_content(path: str | pathlib.Path) -> str:
        md5_hash = hashlib.md5()
        with open(path, "rb") as f:
            while chunk := f.read(_DEFAULT_CHUNK_SIZE):
                md5_hash.update(chunk)
        return md5_hash.hexdigest()

    def _walk_entries(self) -> list[tuple[str, os.DirEntry | None, bool]]:
        root_path = str(self.path)
        # Normalize root path to include a separator at the end
        prefix = root_path if root_path.endswith(os.sep) else root_path + os.sep
        prefix_len = len(prefix)

        # Returns (relative_path, DirEntry, is_file) tuples, sorted by relative
        # path. Empty directories are yielded as (relative_path, None, False).
        results: list[tuple[str, os.DirEntry | None, bool]] = []
        # Manually walk directories non recursively with a stack using `os.scandir()`
        # since `pathlib.glob()` adds significant overhead creating `Path` objects
        stack = deque([root_path])
        while stack:
            current = stack.pop()
            with os.scandir(current) as iterator:
                entries = list(iterator)

            if not entries and current != root_path:
                results.append((current[prefix_len:], None, False))

            for entry in entries:
                # In this order: `is_dir()` fails for a link that leads to itself.
                if not _is_link(entry) and entry.is_dir():
                    stack.append(entry.path)
                else:
                    results.append((entry.path[prefix_len:], entry, True))

        results.sort(key=lambda item: item[0])
        return results

    @property
    def exists_on_disk(self) -> bool:
        return self.path.exists()

    @property
    def size(self) -> int | None:
        # Manually walk directories non recursively with a stack using os.scandir since
        # pathlib.glob() adds significant overhead creating `Path` objects
        total = 0
        stack = deque([str(self.path)])
        try:
            while stack:
                current = stack.pop()
                with os.scandir(current) as it:
                    for entry in it:
                        if _is_link(entry):
                            continue
                        if entry.is_dir():
                            stack.append(entry.path)
                        else:
                            total += entry.stat().st_size
        except OSError:
            # The directory is not on disk, part of it was removed while it was being
            # walked, or part of it cannot be read. A total of the entries visited before
            # that would be a number nobody can act on. Not an error, because listing and
            # deleting resources read the size, and one directory must not stop those.
            return None
        return total

    @property
    def datetime_modified(self) -> datetime | None:
        stat_result = _stat_or_none(
            self.path, operation="read the modification time of the directory"
        )
        if stat_result is None:
            return None
        return datetime.fromtimestamp(stat_result.st_mtime, UTC)

    def compute_md5_checksum(self, force_checksum_refresh: bool = False) -> str | None:
        overall_hash = hashlib.md5()
        seen_paths: set[str] = set()

        # Single walk: stat every entry once. Only files whose (size, mtime) have
        # actually changed since last time get their content re-read and re-hashed;
        # everything else reuses its cached per-file hash.
        try:
            walked_entries = self._walk_entries()
        except _RESOURCE_MISSING_ERRORS:
            self._file_hash_cache = {}
            self._cached_md5_checksum = None
            return None
        except OSError as exc:
            raise _filesystem_error(
                operation="walk the directory to compute its checksum",
                path=self.path,
                exc=exc,
            ) from exc

        for rel_path, entry, is_file in walked_entries:
            seen_paths.add(rel_path)

            if is_file:
                try:
                    if _is_link(entry):
                        overall_hash.update(rel_path.encode())
                        overall_hash.update(os.fsencode(os.readlink(entry.path)))
                        continue

                    stat_result = entry.stat()
                    size, mtime = stat_result.st_size, stat_result.st_mtime

                    cached = self._file_hash_cache.get(rel_path)
                    if (
                        not force_checksum_refresh
                        and cached is not None
                        and cached[0] == size
                        and cached[1] == mtime
                    ):
                        file_hash = cached[2]
                    else:
                        file_hash = self._hash_file_content(entry.path)
                        self._file_hash_cache[rel_path] = (size, mtime, file_hash)
                except _RESOURCE_MISSING_ERRORS:
                    # The entry was removed between the walk and being read. A checksum
                    # over a tree that is changing underneath cannot be made meaningful,
                    # so this reports the same `None` as a directory that is not there.
                    self._file_hash_cache = {}
                    self._cached_md5_checksum = None
                    return None
                except OSError as exc:
                    raise _filesystem_error(
                        operation="read a file in the directory to compute its checksum",
                        path=entry.path,
                        exc=exc,
                    ) from exc

                overall_hash.update(rel_path.encode())
                overall_hash.update(file_hash.encode())
            else:
                # Empty directories contribute their path only, no content to hash.
                overall_hash.update(rel_path.encode())

        # Drop cache entries for files that were removed or renamed since last time.
        for stale_path in set(self._file_hash_cache) - seen_paths:
            del self._file_hash_cache[stale_path]

        self._cached_md5_checksum = overall_hash.hexdigest()
        return self._cached_md5_checksum

    @classmethod
    def from_record(cls, record: RepositoryResourceRecord, path: pathlib.Path) -> Self:
        """Rebuilds the directory resource that `record` describes, stored at `path`.

        Raises:
            ValueError: If `record` does not describe a directory.
        """
        if not record.is_directory:
            raise ValueError(
                f"Repository resource '{record.resource_id}' is not a directory."
            )
        return cls(
            path=path,
            name=record.name,
            description=record.description,
            data=record.data,
            resource_id=record.resource_id,
            datetime_created=record.datetime_created,
        )

    def to_record(self) -> RepositoryResourceRecord:
        """Returns the metadata to persist for this resource."""
        return RepositoryResourceRecord(
            resource_id=self.resource_id,
            name=self.name,
            description=self.description,
            datetime_created=self.datetime_created,
            is_directory=self.is_directory,
            data=self.data,
        )

    @classmethod
    def create(
        cls,
        path: pathlib.Path | str,
        content: bytes | BinaryIO | str | pathlib.Path | None = None,
        archive_file_format: Literal["zip", "tar", "gztar", "bztar", "xztar"]
        | None = None,
        exist_ok: bool = False,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ):
        if isinstance(path, str):
            path = pathlib.Path(path)
        if isinstance(content, str):
            content = pathlib.Path(content)

        # Checked before the directory is made so an unsupported type cannot leave an
        # empty directory behind. Only `None` means "no content": every other
        # unsupported type previously fell past all three branches below and produced a
        # silently empty directory with no error.
        if content is not None and not (
            isinstance(content, pathlib.Path | bytes) or _is_file_object(content)
        ):
            raise TypeError(
                "content must be str, pathlib.Path, bytes, a readable file object or "
                f"None, not {type(content).__name__}"
            )

        if not path.exists():
            with _wrap_filesystem_errors(operation="create the directory", path=path):
                path.mkdir()
        else:
            if not exist_ok:
                raise RepositoryDirectoryAlreadyExistsError(
                    repository_directory_str=str(path),
                )

        if isinstance(content, pathlib.Path):
            # `path` is always already created by this point (either just above via
            # mkdir(), or it pre-existed and exist_ok let us past the check) — so
            # copytree must always be told the destination exists, regardless of
            # `exist_ok`, which governs a different question (was pre-existing OK).
            with _wrap_filesystem_errors(
                operation="copy the source directory into the directory", path=path
            ):
                shutil.copytree(
                    src=content,
                    dst=path,
                    dirs_exist_ok=True,
                )
        elif content is not None:
            stream = io.BytesIO(content) if isinstance(content, bytes) else content
            with (
                _wrap_filesystem_errors(
                    operation="unpack the archive into the directory", path=path
                ),
                tempfile.TemporaryDirectory() as temp_dir_path,
            ):
                archive = pathlib.Path(temp_dir_path) / "archive"
                with archive.open("wb") as file:
                    shutil.copyfileobj(stream, file)
                _unpack_archive(
                    archive=archive,
                    archive_file_format=archive_file_format,
                    directory=path,
                )
        # `content` is `None`, the only remaining option the check above lets through:
        # the directory made at the top of this method is the whole result.

        return cls(path=path, name=name, description=description, data=data)

    @classmethod
    def from_existing_path(
        cls,
        source_path: pathlib.Path | str,
        path: pathlib.Path | str,
        copy: bool = False,
        name: str | None = None,
        description: str = "",
        data: dict[str, JsonValue] | None = None,
    ):
        # Takes a directory that already exists at `source_path` and puts it at `path`, as
        # opposed to `create`, which builds new content there. `copytree` is called
        # without `dirs_exist_ok` because `path` is a destination the caller has just
        # named for this directory: something already sitting there means the caller
        # picked an occupied path, which should fail rather than merge into it.
        if isinstance(source_path, str):
            source_path = pathlib.Path(source_path)
        if isinstance(path, str):
            path = pathlib.Path(path)

        # The failing path is reported as the source, which is what the caller named and
        # what these operations usually fail on. When the destination is at fault instead,
        # the `OSError` carries it in its own message and reaches the caller through
        # `underlying_error`.
        with _wrap_filesystem_errors(
            operation="copy the directory" if copy else "move the directory",
            path=source_path,
        ):
            # Moving takes either kind.
            if source_path.is_file():
                raise NotADirectoryError("The path is a file.")
            if copy:
                shutil.copytree(str(source_path), path)
            else:
                shutil.move(str(source_path), path)

        return cls(
            path=path,
            name=name if name else source_path.name,
            description=description,
            data=data,
        )

    def delete(self) -> None:
        # Renamed first, which either takes the whole directory away or fails and changes
        # nothing. Removing it in place could stop half way, at a file in use, and leave
        # a resource that looks intact but has lost files.
        #
        # A missing directory is reported from the rename itself rather than from a
        # preceding existence check, for the same reason as `RepositoryFile.delete`.
        removed_path = self.path.with_name(f"{self.path.name}.deleting")
        with _wrap_filesystem_errors(operation="delete the directory", path=self.path):
            try:
                self.path.rename(removed_path)
            except _RESOURCE_MISSING_ERRORS:
                raise RepositoryDirectoryDoesNotExistError(
                    repository_directory_str=str(self),
                ) from None
        try:
            rmtree_clearing_readonly(path=removed_path)
        except OSError as exc:
            _logger.warning(
                "Deleted directory {}, but some of its files could not be removed from "
                "'{}'. {}: {}",
                self,
                removed_path,
                type(exc).__name__,
                exc,
            )

    def to_json(
        self, include_checksum: bool = False, force_checksum_refresh: bool = False
    ) -> dict[str, JsonValue]:
        dt_modified = self.datetime_modified

        return {
            "resource_id": str(self.resource_id),
            "name": self.name,
            "description": self.description,
            "size": self.size,
            "exists_on_disk": self.exists_on_disk,
            "md5_checksum": self.compute_md5_checksum(
                force_checksum_refresh=force_checksum_refresh
            )
            if include_checksum
            else None,
            "datetime_created": self.datetime_created.isoformat(),
            "datetime_modified": dt_modified.isoformat()
            if dt_modified is not None
            else None,
            "is_directory": self.is_directory,
            "data": copy.deepcopy(self.data),
        }
