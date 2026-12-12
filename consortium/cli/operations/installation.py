import contextlib
import json
import keyword
import pathlib
import re
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.parse
import urllib.request
import zipfile
from collections.abc import Callable, Generator
from dataclasses import dataclass, field

from consortium.cli.operations.extensions import (
    BatchResult,
    ItemFailure,
    ItemSuccess,
    find_manifests,
)
from consortium.cli.operations.manifests import (
    read_manifest,
    set_manifest_type,
)
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.extension_discovery import (
    EXTENSION_DIRECTORIES,
    MANIFEST_FILE_NAME,
    is_searchable_directory_name,
)
from consortium.server.models.extension_models import ExtensionType

INSTALL_IGNORE = (
    ".git",
    "__pycache__",
    "*.pyc",
    ".ruff_cache",
    ".mypy_cache",
    ".pytest_cache",
)


@dataclass
class InstallationPlan:
    source: str
    identifier: str
    destination: pathlib.Path
    extension_type: ExtensionType
    valid: bool
    error: str | None
    # The source manifest has no `type`, so the installed copy gets `extension_type`.
    write_type: bool = False
    # The destination is not in `extension_type`'s category folder.
    outside_category: bool = False


@dataclass
class InstallationResult(BatchResult):
    plan: list[InstallationPlan] = field(default_factory=list)


def validate_destination_name(name: str) -> str:
    if (
        not name
        or not name.isidentifier()
        or keyword.iskeyword(name)
        or re.fullmatch(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])", name)
    ):
        raise CLIUsageError(
            f"Invalid destination name {name!r}; use a Python package identifier."
        )
    # Discovery never looks inside such a folder, so an extension there is never found.
    if not is_searchable_directory_name(name):
        raise CLIUsageError(
            f"Invalid destination name {name!r}: the server does not look inside "
            "folders with this name."
        )
    return name


def outside_category_note(identifier: str, extension_type: ExtensionType) -> str:
    return (
        f"Note: {identifier} is outside the {EXTENSION_DIRECTORIES[extension_type]}/ "
        f"folder, where {extension_type} extensions go by default. The server still "
        "loads it: folders are a convention, not a rule."
    )


def resolve_destination(
    extensions_directory: pathlib.Path,
    extension_type: ExtensionType,
    folder: str,
    destination: str | None,
) -> tuple[pathlib.Path, bool]:
    """Decides where a new extension goes.

    Args:
        extensions_directory: The extensions directory.
        extension_type: The kind of the extension, which picks its default category folder.
        folder: The folder name inside the category folder, used when there is no override.
        destination: The override: a path relative to the extensions directory, or an
            absolute one inside it.

    Returns:
        The destination, and whether it is outside the kind's category folder.

    Raises:
        CLIUsageError: If the override is outside the extensions directory, is not a
            chain of plain package names, or is inside another extension.
    """
    category_path = extensions_directory / EXTENSION_DIRECTORIES[extension_type]
    if destination is None:
        result = category_path / folder
        outside_category = False
    else:
        requested = pathlib.Path(destination)
        if not requested.is_absolute():
            requested = extensions_directory / requested
        resolved = requested.resolve()
        try:
            relative = resolved.relative_to(extensions_directory.resolve())
        except ValueError:
            raise CLIUsageError(
                f"Destination {destination!r} is outside the extensions directory."
            ) from None
        if not relative.parts:
            raise CLIUsageError(
                "Destination must be a folder inside the extensions directory."
            )
        # The extension is imported by its path, so every part must be a package name.
        for part in relative.parts:
            validate_destination_name(name=part)
        result = extensions_directory.joinpath(*relative.parts)
        outside_category = not resolved.is_relative_to(category_path.resolve())
    # Discovery stops at an extension's root, so one placed inside another (the default
    # category folder included, if an extension was put there) is never found.
    for parent in result.parents:
        if parent == extensions_directory:
            break
        if (parent / MANIFEST_FILE_NAME).exists():
            raise CLIUsageError(
                f"Destination {result.relative_to(extensions_directory).as_posix()!r} "
                f"is inside the extension "
                f"{parent.relative_to(extensions_directory).as_posix()}, so the "
                "server would never find it."
            )
    return result, outside_category


def stage_and_place_directory(
    staging_parent: pathlib.Path,
    populate: Callable[[pathlib.Path], None],
    destination: pathlib.Path,
) -> None:
    try:
        if destination.exists() or destination.is_symlink():
            raise CLIOperationError(f"Destination already exists: {destination}")
        staging_parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".consortium_stage_", dir=staging_parent
        ) as temporary:
            staged = pathlib.Path(temporary) / "extension"
            staged.mkdir()
            populate(staged)
            if destination.exists() or destination.is_symlink():
                raise CLIOperationError(f"Destination already exists: {destination}")
            destination.parent.mkdir(parents=True, exist_ok=True)
            staged.rename(destination)
    except OSError as error:
        raise CLIOperationError(f"Cannot place {destination}: {error}") from error


ARCHIVE_EXTENSIONS = (".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".zip", ".tar")


def _derive_source_folder_name(source: str, kind: str) -> str:
    if kind == "git":
        raw = urllib.parse.urlsplit(source).path
        if not raw and ":" in source:
            raw = source.rsplit(":", 1)[-1]
        candidate = pathlib.PurePosixPath(raw.rstrip("/")).name
        if candidate.lower().endswith(".git"):
            candidate = candidate[:-4]
    else:
        raw = urllib.parse.urlsplit(source).path
        candidate = pathlib.PurePosixPath(raw.rstrip("/")).name
        lower = candidate.lower()
        for extension in ARCHIVE_EXTENSIONS:
            if lower.endswith(extension):
                candidate = candidate[: -len(extension)]
                break
    sanitized = re.sub(r"\W+", "_", candidate, flags=re.UNICODE).strip("_").lower()
    try:
        return validate_destination_name(name=sanitized)
    except CLIUsageError:
        # Unusable source names fall back to a fixed folder; --name still overrides.
        return "source"


def detect_source_kind(source: str) -> str:
    if pathlib.Path(source).is_dir():
        return "local"
    parsed = urllib.parse.urlsplit(source)
    path = parsed.path.lower()
    if source.startswith(("git@", "ssh://")) or path.endswith(".git"):
        return "git"
    if parsed.scheme in ("http", "https"):
        if path.endswith(ARCHIVE_EXTENSIONS):
            return "archive"
        raise CLIUsageError(
            "Cannot determine source kind; pass --source-kind local, git, or archive."
        )
    return "local"


def _safe_archive_path(name: str, root: pathlib.Path) -> pathlib.Path:
    normalized = name.replace("\\", "/")
    path = pathlib.PurePosixPath(normalized)
    if path.is_absolute() or ".." in path.parts or ":" in normalized:
        raise CLIOperationError(f"Unsafe archive path: {name!r}")
    destination = root.joinpath(*path.parts)
    if not destination.resolve().is_relative_to(root.resolve()):
        raise CLIOperationError(f"Archive path escapes extraction directory: {name!r}")
    return destination


def extract_archive(archive_path: pathlib.Path, destination: pathlib.Path) -> None:
    try:
        if zipfile.is_zipfile(archive_path):
            with zipfile.ZipFile(archive_path) as archive:
                for member in archive.infolist():
                    _safe_archive_path(name=member.filename, root=destination)
                    if stat.S_ISLNK(member.external_attr >> 16):
                        raise CLIOperationError(
                            f"Archive symlink is not allowed: {member.filename}"
                        )
                archive.extractall(path=destination)
        else:
            with tarfile.open(name=archive_path) as archive:
                for member in archive.getmembers():
                    _safe_archive_path(name=member.name, root=destination)
                    if member.issym() or member.islnk():
                        # Reject links entirely; copied projects must be self-contained.
                        raise CLIOperationError(
                            f"Archive link is not allowed: {member.name}"
                        )
                archive.extractall(path=destination, filter="data")
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as error:
        raise CLIOperationError(f"Cannot extract archive: {error}") from error


@contextlib.contextmanager
def acquire_source(
    source: str, source_kind: str | None = None, ref: str | None = None
) -> Generator[pathlib.Path]:
    kind = source_kind or detect_source_kind(source=source)
    if kind not in ("local", "git", "archive"):
        raise CLIUsageError(f"Unknown source kind: {kind}")
    if ref is not None and kind != "git":
        raise CLIUsageError("--ref requires a git source.")
    try:
        if kind == "local":
            directory = pathlib.Path(source).resolve()
            if not directory.is_dir():
                raise CLIUsageError(f"Local source is not a directory: {source}")
            yield directory
            return
        with tempfile.TemporaryDirectory(prefix="consortium_source_") as temporary:
            directory = pathlib.Path(temporary) / _derive_source_folder_name(
                source=source, kind=kind
            )
            if kind == "git":
                subprocess.run(
                    ["git", "clone", "--depth", "1", "--", source, str(directory)],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if ref is not None:
                    if ref.startswith("-"):
                        raise CLIUsageError("Git ref must not start with '-'.")
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            str(directory),
                            "fetch",
                            "--depth",
                            "1",
                            "origin",
                            ref,
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
                    subprocess.run(
                        [
                            "git",
                            "-C",
                            str(directory),
                            "checkout",
                            "--detach",
                            "FETCH_HEAD",
                        ],
                        check=True,
                        capture_output=True,
                        text=True,
                    )
            else:
                if urllib.parse.urlsplit(source).scheme not in ("http", "https"):
                    raise CLIUsageError("Archive source must be an HTTP or HTTPS URL.")
                archive_path = pathlib.Path(temporary) / "download"
                with (
                    urllib.request.urlopen(source, timeout=60) as response,
                    archive_path.open("wb") as output,
                ):
                    shutil.copyfileobj(response, output)
                directory.mkdir()
                extract_archive(archive_path=archive_path, destination=directory)
            yield directory
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise CLIOperationError(f"Cannot acquire extension source: {error}") from error


def discover_projects(source_directory: pathlib.Path) -> dict[str, pathlib.Path]:
    return {
        manifest.parent.relative_to(source_directory).as_posix(): manifest.parent
        for manifest in find_manifests(directory=source_directory)
    }


def plan_installations(
    extensions_directory: pathlib.Path,
    source_directory: pathlib.Path,
    extension_type: ExtensionType | None = None,
    selections: list[str] | None = None,
    install_all: bool = False,
    name: str | None = None,
    allow_invalid: bool = False,
    destination_override: str | None = None,
) -> list[InstallationPlan]:
    projects = discover_projects(source_directory=source_directory)
    if not projects:
        raise CLIUsageError("No manifest.json projects were found in the source.")
    if selections and install_all:
        raise CLIUsageError("Use either --select or --all.")
    selected = list(
        dict.fromkeys(
            value.replace("\\", "/").rstrip("/") or "." for value in selections or []
        )
    )
    if not selected:
        if len(projects) != 1 and not install_all:
            raise CLIUsageError(
                "Multiple projects found; pass --select <rel-path> or --all: "
                + ", ".join(projects)
            )
        selected = list(projects)
    if any(value not in projects for value in selected):
        raise CLIUsageError(
            "Unknown --select path. Available projects: " + ", ".join(projects)
        )
    if name is not None and len(selected) != 1:
        raise CLIUsageError("--name is only allowed for a single selected extension.")
    if destination_override is not None and len(selected) != 1:
        raise CLIUsageError(
            "--destination is only allowed for a single selected extension."
        )
    if destination_override is not None and name is not None:
        raise CLIUsageError("Use either --name or --destination.")
    plans = []
    destinations = set()
    for relative in selected:
        project = projects[relative]
        manifest_path = project / "manifest.json"
        manifest, error = read_manifest(manifest_path=manifest_path, require_type=False)
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError:
            raw = None
        declared = raw.get("type") if isinstance(raw, dict) else None
        if (
            isinstance(raw, dict)
            and "type" in raw
            and (not isinstance(declared, str) or declared not in EXTENSION_DIRECTORIES)
        ):
            raise CLIUsageError(
                f"{relative}: manifest declares an unsupported type {declared!r}."
            )
        if (
            declared is not None
            and extension_type is not None
            and declared != extension_type
        ):
            raise CLIUsageError(
                f"{relative}: manifest type {declared!r} conflicts with --type {extension_type!r}."
            )
        kind = declared or extension_type
        if kind is None:
            raise CLIUsageError(
                f"{relative}: manifest omits type, which the server requires; "
                "pass --type to write it into the installed manifest."
            )
        if manifest is None and not allow_invalid:
            raise CLIOperationError(f"{relative}: invalid manifest: {error}")
        write_type = declared is None
        if write_type and not isinstance(raw, dict):
            raise CLIOperationError(
                f"{relative}: cannot write the type into a manifest that is not a "
                "JSON object."
            )
        # The folder name is used only for the default destination; an override names
        # its own (and is refused with --name).
        folder = (
            validate_destination_name(name=name if name is not None else project.name)
            if destination_override is None
            else ""
        )
        destination, outside_category = resolve_destination(
            extensions_directory=extensions_directory,
            extension_type=kind,
            folder=folder,
            destination=destination_override,
        )
        if destination.resolve().is_relative_to(project.resolve()):
            raise CLIUsageError(
                "Cannot install an extension inside its own source directory."
            )
        if not destination.parent.resolve().is_relative_to(
            extensions_directory.resolve()
        ):
            raise CLIOperationError(
                f"Destination escapes extensions directory: {destination}"
            )
        if (
            destination.exists()
            or destination.is_symlink()
            or destination in destinations
        ):
            raise CLIOperationError(
                f"Destination already exists or is selected twice: {destination}"
            )
        destinations.add(destination)
        # A local source may contain links to files outside the selected project.
        if any(path.is_symlink() or path.is_junction() for path in project.rglob("*")):
            raise CLIOperationError(
                f"Source project contains a filesystem link: {relative}"
            )
        plans.append(
            InstallationPlan(
                source=relative,
                identifier=destination.relative_to(extensions_directory).as_posix(),
                destination=destination,
                extension_type=kind,
                valid=manifest is not None,
                error=error,
                write_type=write_type,
                outside_category=outside_category,
            )
        )
    return plans


def place_installations(
    source_directory: pathlib.Path, plans: list[InstallationPlan], dry_run: bool = False
) -> InstallationResult:
    result = InstallationResult(plan=plans)
    for plan in plans:
        try:
            if not dry_run:

                def populate(
                    staged: pathlib.Path,
                    source: pathlib.Path = source_directory / plan.source,
                    write_type: ExtensionType | None = plan.extension_type
                    if plan.write_type
                    else None,
                ) -> None:
                    shutil.copytree(
                        src=source,
                        dst=staged,
                        ignore=shutil.ignore_patterns(*INSTALL_IGNORE),
                        dirs_exist_ok=True,
                    )
                    if write_type is not None:
                        set_manifest_type(
                            manifest_path=staged / "manifest.json",
                            extension_type=write_type,
                        )

                stage_and_place_directory(
                    staging_parent=plan.destination.parent,
                    populate=populate,
                    destination=plan.destination,
                )
            result.successes.append(
                ItemSuccess(identifier=plan.identifier, changed=True)
            )
        except (OSError, CLIOperationError) as error:
            result.failures.append(
                ItemFailure(identifier=plan.identifier, error=str(error))
            )
    return result


def install_extensions(
    extensions_directory: pathlib.Path,
    source: str,
    source_kind: str | None = None,
    extension_type: ExtensionType | None = None,
    selections: list[str] | None = None,
    install_all: bool = False,
    name: str | None = None,
    ref: str | None = None,
    allow_invalid: bool = False,
    destination: str | None = None,
    dry_run: bool = False,
) -> InstallationResult:
    with acquire_source(
        source=source, source_kind=source_kind, ref=ref
    ) as source_directory:
        plans = plan_installations(
            extensions_directory=extensions_directory,
            source_directory=source_directory,
            extension_type=extension_type,
            selections=selections,
            install_all=install_all,
            name=name,
            allow_invalid=allow_invalid,
            destination_override=destination,
        )
        return place_installations(
            source_directory=source_directory, plans=plans, dry_run=dry_run
        )
