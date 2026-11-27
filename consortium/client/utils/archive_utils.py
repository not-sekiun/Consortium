import asyncio
import os
import pathlib
import shutil
import stat
import tempfile
import zipfile


class UnsafeArchiveError(ValueError):
    pass


def sanitize_default_resource_filename(resource_name: str, resource_id: str) -> str:
    candidate = pathlib.PureWindowsPath(resource_name).name
    if candidate in ("", ".", ".."):
        return resource_id
    return candidate


def resolve_download_output_path(
    resource_name: str,
    resource_id: str,
    is_directory: bool,
    output_arg: str | None,
    decompress: bool,
) -> pathlib.Path:
    if output_arg:
        return pathlib.Path(output_arg).resolve()
    safe_name = sanitize_default_resource_filename(resource_name, resource_id)
    if is_directory and not decompress:
        return pathlib.Path(f"{safe_name}.zip").resolve()
    return pathlib.Path(safe_name).resolve()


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

    stripped = normalized.strip("/")
    if stripped in ("", "."):
        return None

    resolved_dest = destination_dir.resolve()
    target = (resolved_dest / pathlib.PurePosixPath(normalized)).resolve()
    if not target.is_relative_to(resolved_dest):
        raise UnsafeArchiveError(
            f"Archive member '{member_name}' escapes destination directory"
        )
    return target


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
    output_dir = output_directory_path.resolve()
    if output_dir.is_dir():
        raise FileExistsError(f"Destination '{output_dir}' is an existing directory")
    if output_dir.exists() and not overwrite_existing_file:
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
                if info.is_dir() or info.filename.endswith("\\"):
                    target.mkdir(parents=True, exist_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info, "r") as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)

        if output_dir.is_dir():
            raise FileExistsError(
                f"Destination '{output_dir}' is an existing directory"
            )
        if output_dir.exists():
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
