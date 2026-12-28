import os
from pathlib import Path


def atomic_write_bytes(path: Path, data: bytes) -> int:
    """Write a file so that an interrupted write never leaves it half-written.

    A reader sees either the old file or the complete new one. The data is written to a
    temporary file next to the target, which then replaces it. A temporary file left by a
    crash is overwritten by the next write.

    Args:
        path: File to write or replace.
        data: Complete new contents of the file.

    Returns:
        The number of bytes written.

    Raises:
        OSError: If the file cannot be written. The old file is left as it was.
    """
    temp_path = path.with_name(path.name + ".tmp")
    with temp_path.open("wb") as temp_file:
        temp_file.write(data)
        temp_file.flush()
        os.fsync(temp_file.fileno())
    os.replace(temp_path, path)
    return len(data)


def ensure_within_root(
    path: str | os.PathLike[str], root: str | os.PathLike[str]
) -> Path:
    """Resolve a path and verify that it is contained by a root directory.

    Args:
        path: Path to resolve and validate.
        root: Directory that must contain the resolved path.

    Returns:
        The resolved path.

    Raises:
        ValueError: If the resolved path is outside the resolved root directory.
    """
    resolved_path = Path(path).resolve()
    resolved_root = Path(root).resolve()

    try:
        resolved_path.relative_to(resolved_root)
    except ValueError as error:
        raise ValueError(f"{resolved_path} is outside {resolved_root}") from error

    return resolved_path


def unique_path(path: str | os.PathLike[str]) -> Path:
    """Return a path that does not currently exist.

    Args:
        path: Preferred path to use.

    Returns:
        The preferred path when available, otherwise a suffixed alternative path.
    """
    requested_path = Path(path)
    if not requested_path.exists():
        return requested_path

    suffix = requested_path.suffix
    stem = requested_path.stem
    parent = requested_path.parent
    index = 1

    while True:
        candidate = parent / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1
