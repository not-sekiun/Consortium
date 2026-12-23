import contextlib
import os
import pathlib
import shutil
import stat
from collections.abc import Callable

_FILESYSTEM_ERRORS: tuple[type[Exception], ...] = (OSError,)


@contextlib.contextmanager
def wrap_filesystem_errors(
    error_type: Callable[..., Exception],
    operation: str,
    path: pathlib.Path | str,
):
    # Converts a raw filesystem exception into whichever typed domain error the calling
    # module reports its own failures through. `error_type` is injected rather than fixed
    # because the same wrapping is wanted from both the service layer
    # (`ConsortiumDirectoryFileSystemError`) and the object
    # layer (`RepositoryResourceFileSystemError`), which sit in separate exception
    # hierarchies. It must accept `operation`, `path` and `underlying_error` keyword
    # arguments.
    try:
        yield
    except _FILESYSTEM_ERRORS as exc:
        raise error_type(
            operation=operation,
            path=str(path),
            underlying_error=f"{type(exc).__name__}: {exc}",
        ) from exc


def atomic_write_bytes(path: pathlib.Path, data: bytes) -> int:
    # Writes to a sibling temp file, flushes and fsyncs it, then os.replace()s it over
    # the target. os.replace is atomic on the same filesystem, so an interrupted write
    # can never leave the target truncated or half-written: readers see either the old
    # file or the complete new one. A leftover ".tmp" after a crash is harmless and is
    # overwritten by the next write. Callers wrap this in their own filesystem-error
    # context so OSErrors still map to their domain error. Returns the bytes written.
    temp_path = path.with_name(path.name + ".tmp")
    with temp_path.open("wb") as temp_file:
        temp_file.write(data)
        temp_file.flush()
        os.fsync(temp_file.fileno())
    os.replace(temp_path, path)
    return len(data)


def _clear_readonly_and_retry(
    func: Callable[[str], object], path: str, exc: BaseException
) -> None:
    # Windows refuses to delete files with the read-only attribute (common in .git
    # objects). Clearing it and retrying once lets other PermissionErrors propagate.
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, os.stat(path).st_mode | stat.S_IWRITE)
    func(path)


def unlink_clearing_readonly(path: pathlib.Path) -> None:
    try:
        path.unlink()
    except PermissionError as exc:
        _clear_readonly_and_retry(func=os.unlink, path=str(path), exc=exc)


def rmtree_clearing_readonly(path: pathlib.Path) -> None:
    shutil.rmtree(path, onexc=_clear_readonly_and_retry)
