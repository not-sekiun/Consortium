import asyncio
import os
import pathlib
import re
import shutil
import stat
import tempfile
import zipfile

from consortium.api.models.terminal_text import escape_text


class UnsafeArchiveError(ValueError):
    pass


def sanitize_default_resource_filename(resource_name: str, resource_id: str) -> str:
    if "\x00" in resource_name:
        return resource_id
    # Windows allows none of these in a file name, and writes a name with `:` to a
    # hidden stream of another file. Escaped, since a character that reverses text can make
    # an .exe look like a .pdf.
    leaf = re.split(r"[\\/]", resource_name)[-1]
    candidate = re.sub(r'[<>:"|?*\\\t\n]', "_", escape_text(leaf))
    if candidate in ("", ".", ".."):
        return resource_id
    return candidate


def _normalize_output_path(path: pathlib.Path) -> pathlib.Path:
    if path.name in ("", ".", ".."):
        return path.resolve()
    return path.parent.resolve() / path.name


def resolve_download_output_path(
    resource_name: str,
    resource_id: str,
    is_directory: bool,
    output_arg: str | None,
    decompress: bool,
) -> pathlib.Path:
    if output_arg:
        return _normalize_output_path(pathlib.Path(output_arg))
    safe_name = sanitize_default_resource_filename(resource_name, resource_id)
    if is_directory and not decompress:
        return _normalize_output_path(pathlib.Path(f"{safe_name}.zip"))
    return _normalize_output_path(pathlib.Path(safe_name))


def validate_zip_member_path(
    member_name: str, destination_dir: pathlib.Path
) -> pathlib.Path | None:
    if "\x00" in member_name:
        raise UnsafeArchiveError(
            f"Archive member name contains NUL byte: {member_name!r}"
        )

    win_path = pathlib.PureWindowsPath(member_name)
    posix_path = pathlib.PurePosixPath(member_name)

    if (
        win_path.is_absolute()
        or posix_path.is_absolute()
        or bool(win_path.drive)
        or bool(win_path.root)
        or bool(posix_path.root)
        or member_name.startswith("/")
        or member_name.startswith("\\")
    ):
        raise UnsafeArchiveError(
            f"Archive member '{member_name}' has an absolute or anchored path"
        )

    normalized = member_name.replace("\\", "/")
    parts = pathlib.PurePosixPath(normalized).parts
    if ".." in parts:
        raise UnsafeArchiveError(
            f"Archive member '{member_name}' contains parent traversal"
        )

    if not parts:
        return None

    resolved_dest = destination_dir.resolve()
    target = (resolved_dest / pathlib.PurePosixPath(normalized)).resolve()
    if target == resolved_dest:
        return None
    if not target.is_relative_to(resolved_dest):
        raise UnsafeArchiveError(
            f"Archive member '{member_name}' escapes destination directory"
        )
    return target


def _is_zip_dir_entry(info: zipfile.ZipInfo) -> bool:
    mode = info.external_attr >> 16
    normalized = info.filename.replace("\\", "/")
    return (
        info.is_dir()
        or info.filename.endswith("\\")
        or stat.S_ISDIR(mode)
        or normalized.endswith("/.")
    )


def _validate_zip_info(
    info: zipfile.ZipInfo, destination_dir: pathlib.Path
) -> pathlib.Path | None:
    mode = info.external_attr >> 16
    file_type = stat.S_IFMT(mode)
    if stat.S_ISLNK(mode):
        raise UnsafeArchiveError(
            f"Archive member '{info.filename}' is a symlink, which is not allowed"
        )
    if file_type not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise UnsafeArchiveError(
            f"Archive member '{info.filename}' has unsupported special file type"
        )
    return validate_zip_member_path(info.filename, destination_dir)


def _extract_zip_archive_sync(
    archive_file_path: pathlib.Path,
    output_directory_path: pathlib.Path,
    overwrite_existing_file: bool = False,
) -> None:
    output_dir = _normalize_output_path(output_directory_path)
    if output_dir.is_dir():
        raise FileExistsError(f"Destination '{output_dir}' is an existing directory")
    if (output_dir.exists() or output_dir.is_symlink()) and not overwrite_existing_file:
        raise FileExistsError(f"Destination '{output_dir}' already exists")

    staging_dir = pathlib.Path(
        tempfile.mkdtemp(
            prefix=f".{output_dir.name}.",
            suffix=".extract",
            dir=output_dir.parent,
        )
    )
    try:
        with zipfile.ZipFile(archive_file_path, "r") as zf:
            pairs = []
            for info in zf.infolist():
                target = _validate_zip_info(info, staging_dir)
                pairs.append((info, target))

            for info, target in pairs:
                if target is None:
                    continue
                if _is_zip_dir_entry(info):
                    if target.exists() and not target.is_dir():
                        raise UnsafeArchiveError(
                            f"Archive member '{info.filename}' conflicts with an existing file"
                        )
                    try:
                        target.mkdir(parents=True, exist_ok=True)
                    except (FileExistsError, NotADirectoryError) as exc:
                        raise UnsafeArchiveError(
                            f"Archive member '{info.filename}' conflicts with an existing file"
                        ) from exc
                else:
                    try:
                        target.parent.mkdir(parents=True, exist_ok=True)
                    except (FileExistsError, NotADirectoryError) as exc:
                        raise UnsafeArchiveError(
                            f"Archive member '{info.filename}' conflicts with an existing file"
                        ) from exc
                    if target.exists() and target.is_dir():
                        raise UnsafeArchiveError(
                            f"Archive member '{info.filename}' conflicts with an existing directory"
                        )
                    try:
                        with zf.open(info, "r") as src, target.open("wb") as dst:
                            shutil.copyfileobj(src, dst)
                    except IsADirectoryError as exc:
                        raise UnsafeArchiveError(
                            f"Archive member '{info.filename}' conflicts with an existing directory"
                        ) from exc

        if output_dir.is_dir():
            raise FileExistsError(
                f"Destination '{output_dir}' is an existing directory"
            )
        if output_dir.exists() or output_dir.is_symlink():
            if not overwrite_existing_file:
                raise FileExistsError(f"Destination '{output_dir}' already exists")
            output_dir.unlink()
        os.rename(staging_dir, output_dir)
    except BaseException:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise


async def extract_zip_archive_to_directory(
    archive_file_path: pathlib.Path,
    output_directory_path: pathlib.Path,
    *,
    overwrite_existing_file: bool = False,
) -> None:
    await asyncio.to_thread(
        _extract_zip_archive_sync,
        archive_file_path,
        output_directory_path,
        overwrite_existing_file,
    )
