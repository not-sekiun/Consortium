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
from consortium.cli.operations.manifests import read_manifest
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.extension_discovery import EXTENSION_DIRECTORIES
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
    return name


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
    plans = []
    destinations = set()
    for relative in selected:
        project = projects[relative]
        manifest_path = project / "manifest.json"
        manifest, error = read_manifest(manifest_path=manifest_path)
        try:
            raw = json.loads(manifest_path.read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError:
            raw = {}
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
            raise CLIUsageError(f"{relative}: manifest omits type; pass --type.")
        if manifest is None and not allow_invalid:
            raise CLIOperationError(f"{relative}: invalid manifest: {error}")
        folder = validate_destination_name(
            name=name if name is not None else project.name
        )
        destination = extensions_directory / EXTENSION_DIRECTORIES[kind] / folder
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
                ) -> None:
                    shutil.copytree(
                        src=source,
                        dst=staged,
                        ignore=shutil.ignore_patterns(*INSTALL_IGNORE),
                        dirs_exist_ok=True,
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
        )
        return place_installations(
            source_directory=source_directory, plans=plans, dry_run=dry_run
        )
