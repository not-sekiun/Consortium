import ntpath
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Literal

from consortium.cli.context import CLIContext
from consortium.cli.operations.extensions import BatchResult, ItemFailure, ItemSuccess
from consortium.cli.output import CLIOperationError, CLIUsageError
from consortium.server.exceptions.infrastructure_exceptions.database_exceptions import (
    BaseDatabaseError,
)
from consortium.server.exceptions.object_exceptions.repository_object_exceptions import (
    RepositoryResourceFileSystemError,
)
from consortium.server.exceptions.service_exceptions.database_service_exceptions import (
    IncompatibleDatabaseSchemaError,
    PersistentDatabaseUnavailableError,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    RepositoryServiceError,
)
from consortium.server.models.repository_models import RepositoryName
from consortium.server.objects.repository_objects import (
    RepositoryDirectory,
    RepositoryFile,
)
from consortium.server.services.repository_service import RepositoryService
from consortium.server.utils import rmtree_clearing_readonly, unlink_clearing_readonly

PROTECTED_NAMES = {".gitkeep"}
type Resource = RepositoryFile | RepositoryDirectory
type Status = Literal["tracked", "missing", "untracked"]


@dataclass
class RepositoryResourceEntry:
    repository: RepositoryName
    status: Status
    resource_id: str | None
    relative_path: str | None
    name: str
    description: str
    is_directory: bool
    exists_on_disk: bool
    size: int | None
    datetime_created: str | None
    datetime_modified: str | None
    md5_checksum: str | None
    data: dict[str, Any]


@dataclass
class RepositorySummary:
    repository: RepositoryName
    tracked_count: int
    missing_count: int
    untracked_count: int
    total_size: int


@dataclass
class RepositoryExportResult:
    repository: RepositoryName
    source: str
    destination: pathlib.Path
    is_directory: bool
    size: int | None


@dataclass
class RepositoryOpenResult:
    repository: RepositoryName
    source: str
    exported_path: pathlib.Path
    is_directory: bool


@dataclass
class RepositoryClearPlan:
    repository: RepositoryName
    tracked_ids: list[str]
    missing_ids: list[str]
    untracked_paths: list[str]
    include_untracked: bool


@dataclass
class RepositoryClearResult(RepositoryClearPlan):
    dry_run: bool
    successes: list[ItemSuccess] = field(default_factory=list)
    failures: list[ItemFailure] = field(default_factory=list)


@asynccontextmanager
async def _loaded_repository(
    context: CLIContext, repository: RepositoryName
) -> AsyncGenerator[RepositoryService]:
    if repository not in RepositoryName:
        raise CLIUsageError(f"Unknown repository: {repository}")
    try:
        services = await context.open_database()
        service = {
            RepositoryName.ASSETS: services.assets_repository_service,
            RepositoryName.ARTIFACTS: services.artifacts_repository_service,
            RepositoryName.PAYLOADS: services.payloads_repository_service,
        }[RepositoryName(repository)]
        await service.load_repository_metadata(reconcile=False)
        yield service
    except (
        PersistentDatabaseUnavailableError,
        IncompatibleDatabaseSchemaError,
        BaseDatabaseError,
        RepositoryServiceError,
        RepositoryResourceFileSystemError,
        OSError,
    ) as error:
        raise CLIOperationError(str(error)) from error


def _entry(
    repository: RepositoryName,
    resource: Resource,
    relative_path: str | None,
    checksum: bool = False,
) -> RepositoryResourceEntry:
    exists = resource.exists_on_disk
    modified = resource.datetime_modified if exists else None
    return RepositoryResourceEntry(
        repository=repository,
        status="untracked"
        if relative_path is not None
        else "tracked"
        if exists
        else "missing",
        resource_id=str(resource.resource_id) if relative_path is None else None,
        relative_path=relative_path,
        name=resource.name,
        description=resource.description,
        is_directory=resource.is_directory,
        exists_on_disk=exists,
        size=resource.size if exists else None,
        datetime_created=resource.datetime_created.isoformat()
        if relative_path is None
        else None,
        datetime_modified=modified.isoformat() if modified is not None else None,
        md5_checksum=resource.compute_md5_checksum(force_checksum_refresh=True)
        if checksum and exists
        else None,
        data=resource.data,
    )


def _untracked_paths(repository_service: RepositoryService) -> list[pathlib.Path]:
    root = repository_service.repository_directory_path
    tracked = {
        str(item.resource_id).lower() for item in repository_service.get_all_resources()
    }
    if not root.exists():
        return []
    return sorted(
        (
            path
            for path in root.iterdir()
            if path.name.lower() not in PROTECTED_NAMES | tracked
        ),
        key=lambda path: (path.name.casefold(), path.name),
    )


def _untracked_resource(path: pathlib.Path) -> Resource:
    factory = RepositoryDirectory if path.is_dir() else RepositoryFile
    return factory(path=path, name=path.name)


async def summarize_repositories(context: CLIContext) -> list[RepositorySummary]:
    summaries = []
    for repository in RepositoryName:
        entries = await list_repository_entries(context=context, repository=repository)
        summaries.append(
            RepositorySummary(
                repository=repository,
                tracked_count=sum(entry.status == "tracked" for entry in entries),
                missing_count=sum(entry.status == "missing" for entry in entries),
                untracked_count=sum(entry.status == "untracked" for entry in entries),
                total_size=sum(entry.size or 0 for entry in entries),
            )
        )
    return summaries


async def list_repository_entries(
    context: CLIContext, repository: RepositoryName, status: Status | None = None
) -> list[RepositoryResourceEntry]:
    if status is not None and status not in ("tracked", "missing", "untracked"):
        raise CLIUsageError(f"Unknown status: {status}")
    async with _loaded_repository(context=context, repository=repository) as service:
        entries = [
            _entry(repository=repository, resource=item, relative_path=None)
            for item in service.get_all_resources()
        ]
        if status in (None, "untracked"):
            for path in _untracked_paths(repository_service=service):
                try:
                    safe_path = resolve_untracked_path(
                        repository_service=service, relative_path=path.name
                    )
                except CLIUsageError:
                    entries.append(
                        RepositoryResourceEntry(
                            repository=repository,
                            status="untracked",
                            resource_id=None,
                            relative_path=path.name,
                            name=path.name,
                            description="",
                            is_directory=path.is_dir()
                            and not (path.is_symlink() or path.is_junction()),
                            exists_on_disk=path.exists(),
                            size=None,
                            datetime_created=None,
                            datetime_modified=None,
                            md5_checksum=None,
                            data={},
                        )
                    )
                    continue
                entries.append(
                    _entry(
                        repository=repository,
                        resource=_untracked_resource(path=safe_path),
                        relative_path=path.name,
                    )
                )
        return sorted(
            (entry for entry in entries if status is None or entry.status == status),
            key=lambda entry: (
                entry.name.casefold(),
                entry.resource_id or entry.relative_path or "",
            ),
        )


def resolve_tracked_resource(
    repository_service: RepositoryService, selector: str
) -> Resource:
    selector = selector.strip().lower()
    if not selector:
        raise CLIUsageError("A non-empty resource ID is required.")
    resources = repository_service.get_all_resources()
    for resource in resources:
        if str(resource.resource_id).lower() == selector:
            return resource
    matches = [
        item for item in resources if str(item.resource_id).lower().startswith(selector)
    ]
    if not matches:
        raise CLIUsageError(f"No resource matches ID: {selector}")
    if len(matches) > 1:
        raise CLIUsageError(
            "Ambiguous resource ID: "
            + ", ".join(sorted(str(item.resource_id) for item in matches))
        )
    return matches[0]


def resolve_untracked_path(
    repository_service: RepositoryService, relative_path: str
) -> pathlib.Path:
    windows_path = pathlib.PureWindowsPath(relative_path)
    parts = relative_path.replace("\\", "/").split("/")
    if (
        not relative_path.strip()
        or "\x00" in relative_path
        or windows_path.drive
        or windows_path.root
        or pathlib.Path(relative_path).is_absolute()
        or any(
            part in ("", ".", "..")
            or ":" in part
            or part.rstrip(" .").lower() in PROTECTED_NAMES
            for part in parts
        )
    ):
        raise CLIUsageError(f"Invalid untracked path: {relative_path!r}")
    root = repository_service.repository_directory_path.resolve()
    resources = repository_service.get_all_resources()
    tracked = {str(item.resource_id).lower() for item in resources}
    if parts[0].rstrip(" .").lower() in tracked:
        raise CLIUsageError("Use a resource ID to select tracked resources.")
    path = root.joinpath(*parts)
    protected = [root / name for name in PROTECTED_NAMES] + [
        item.path for item in resources
    ]

    def validate(candidate: pathlib.Path) -> None:
        resolved = candidate.resolve()
        if resolved == root or not resolved.is_relative_to(root):
            raise CLIUsageError(
                f"Untracked path escapes the repository: {relative_path}"
            )
        for target in protected:
            target_resolved = target.resolve()
            if resolved == target_resolved or resolved.is_relative_to(target_resolved):
                raise CLIUsageError(
                    f"Untracked path aliases a protected or tracked entry: {relative_path}"
                )
            if candidate.exists() and target.exists() and candidate.samefile(target):
                raise CLIUsageError(
                    f"Untracked path aliases a protected or tracked entry: {relative_path}"
                )

    try:
        validate(candidate=path)
        for parent in path.parents:
            if parent == root:
                break
            if parent.is_symlink() or parent.is_junction():
                validate(candidate=parent)
        if not path.exists():
            raise CLIUsageError(f"Untracked path does not exist: {relative_path}")
        # Validate links before resource objects traverse a selected directory.
        pending = [(path, frozenset())]
        while pending:
            current, ancestors = pending.pop()
            if current.is_symlink() or current.is_junction():
                validate(candidate=current)
            if current.is_dir():
                resolved = current.resolve()
                if resolved in ancestors:
                    raise CLIUsageError(
                        f"Untracked path contains a directory cycle: {relative_path}"
                    )
                pending.extend(
                    (child, ancestors | {resolved}) for child in current.iterdir()
                )
    except (OSError, ValueError, RuntimeError) as error:
        raise CLIUsageError(
            f"Invalid untracked path {relative_path!r}: {error}"
        ) from error
    return path


def _select(
    repository_service: RepositoryService,
    resource_id: str | None,
    untracked_path: str | None,
) -> Resource:
    if (resource_id is None) == (untracked_path is None):
        raise CLIUsageError("Supply exactly one resource ID or --untracked path.")
    if resource_id is not None:
        return resolve_tracked_resource(
            repository_service=repository_service, selector=resource_id
        )
    return _untracked_resource(
        path=resolve_untracked_path(
            repository_service=repository_service, relative_path=untracked_path
        )
    )


async def show_repository_entry(
    context: CLIContext,
    repository: RepositoryName,
    resource_id: str | None = None,
    untracked_path: str | None = None,
    include_checksum: bool = True,
) -> RepositoryResourceEntry:
    async with _loaded_repository(context=context, repository=repository) as service:
        resource = _select(
            repository_service=service,
            resource_id=resource_id,
            untracked_path=untracked_path,
        )
        return _entry(
            repository=repository,
            resource=resource,
            relative_path=resource.path.relative_to(
                service.repository_directory_path.resolve()
            ).as_posix()
            if untracked_path is not None
            else None,
            checksum=include_checksum,
        )


def safe_export_filename(name: str, resource_id: str) -> str:
    # Keep only the final path segment so names containing separators cannot write
    # outside the export directory or concatenate parent path segments.
    leaf = re.split(r"[/\\]", name)[-1]
    sanitized = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", leaf).rstrip(" .")
    if not sanitized or sanitized in (".", "..") or ntpath.isreserved(sanitized):
        return resource_id
    return sanitized


async def export_repository_entry(
    context: CLIContext,
    repository: RepositoryName,
    destination_directory: pathlib.Path,
    resource_id: str | None = None,
    untracked_path: str | None = None,
    overwrite: bool = False,
) -> RepositoryExportResult:
    async with _loaded_repository(context=context, repository=repository) as service:
        resource = _select(
            repository_service=service,
            resource_id=resource_id,
            untracked_path=untracked_path,
        )
        root = service.repository_directory_path.resolve()
        directory = destination_directory.resolve()
        if directory.is_relative_to(root):
            raise CLIUsageError(
                "Export destination must be outside the repository directory."
            )
        if not resource.exists_on_disk:
            raise CLIOperationError(
                "Resource is missing on disk: " + str(resource.resource_id)
            )
        destination = directory / safe_export_filename(
            name=resource.name, resource_id=str(resource.resource_id)
        )
        if destination.resolve().is_relative_to(root):
            raise CLIUsageError("Export destination aliases the repository directory.")
        size = resource.size
        if destination.exists() or destination.is_symlink():
            if not overwrite:
                raise CLIOperationError(
                    f"Destination already exists: {destination}; pass --overwrite to replace it."
                )
            _remove_path(path=destination)
        directory.mkdir(parents=True, exist_ok=True)
        if resource.is_directory:
            shutil.copytree(src=resource.path, dst=destination)
        else:
            shutil.copy2(src=resource.path, dst=destination)
        return RepositoryExportResult(
            repository=repository,
            source=str(resource.resource_id)
            if resource_id is not None
            else untracked_path,
            destination=destination,
            is_directory=resource.is_directory,
            size=size,
        )


def open_path_in_viewer(path: pathlib.Path) -> None:
    try:
        if sys.platform == "win32":
            os.startfile(path)
        else:
            subprocess.run(
                args=["open" if sys.platform == "darwin" else "xdg-open", str(path)],
                check=True,
                capture_output=True,
            )
    except (OSError, subprocess.CalledProcessError) as error:
        raise CLIOperationError(f"Cannot open {path}: {error}") from error


async def open_repository_entry(
    context: CLIContext,
    repository: RepositoryName,
    resource_id: str | None = None,
    untracked_path: str | None = None,
) -> RepositoryOpenResult:
    try:
        directory = pathlib.Path(tempfile.mkdtemp(prefix="consortium_repo_open_"))
    except OSError as error:
        raise CLIOperationError(str(error)) from error
    try:
        result = await export_repository_entry(
            context=context,
            repository=repository,
            destination_directory=directory,
            resource_id=resource_id,
            untracked_path=untracked_path,
        )
        open_path_in_viewer(path=result.destination)
    except BaseException:
        shutil.rmtree(path=directory, ignore_errors=True)
        raise
    return RepositoryOpenResult(
        repository=repository,
        source=result.source,
        exported_path=result.destination,
        is_directory=result.is_directory,
    )


def _remove_path(path: pathlib.Path) -> None:
    if path.is_symlink() or not path.is_dir():
        unlink_clearing_readonly(path=path)
    elif path.is_junction():
        path.rmdir()
    else:
        rmtree_clearing_readonly(path=path)


async def _delete_targets(
    repository_service: RepositoryService,
    resource_ids: list[str],
    untracked_paths: list[pathlib.Path],
    dry_run: bool,
) -> BatchResult:
    result = BatchResult()
    for target in resource_ids + untracked_paths:
        identifier = (
            str(target)
            if isinstance(target, str)
            else target.relative_to(
                repository_service.repository_directory_path.resolve()
            ).as_posix()
        )
        try:
            if not dry_run:
                if isinstance(target, str):
                    await repository_service.delete_resource_by_resource_id(
                        resource_id=target
                    )
                else:
                    _remove_path(path=target)
            result.successes.append(
                ItemSuccess(identifier=identifier, changed=not dry_run)
            )
        except (
            BaseDatabaseError,
            RepositoryServiceError,
            RepositoryResourceFileSystemError,
            OSError,
        ) as error:
            result.failures.append(ItemFailure(identifier=identifier, error=str(error)))
    return result


async def delete_repository_entries(
    context: CLIContext,
    repository: RepositoryName,
    resource_ids: list[str] | None = None,
    untracked_paths: list[str] | None = None,
    dry_run: bool = False,
) -> BatchResult:
    if bool(resource_ids) == bool(untracked_paths):
        raise CLIUsageError("Supply either resource IDs or --untracked paths.")
    async with _loaded_repository(context=context, repository=repository) as service:
        ids = list(
            dict.fromkeys(
                str(
                    resolve_tracked_resource(
                        repository_service=service, selector=selector
                    ).resource_id
                )
                for selector in resource_ids or []
            )
        )
        paths = list(
            dict.fromkeys(
                resolve_untracked_path(repository_service=service, relative_path=path)
                for path in untracked_paths or []
            )
        )
        return await _delete_targets(
            repository_service=service,
            resource_ids=ids,
            untracked_paths=paths,
            dry_run=dry_run,
        )


def _clear_plan(
    repository_service: RepositoryService,
    repository: RepositoryName,
    include_untracked: bool,
) -> RepositoryClearPlan:
    resources = repository_service.get_all_resources()
    tracked, missing = [], []
    for resource in resources:
        (tracked if resource.exists_on_disk else missing).append(
            str(resource.resource_id)
        )
    return RepositoryClearPlan(
        repository=repository,
        tracked_ids=sorted(tracked),
        missing_ids=sorted(missing),
        untracked_paths=[
            path.name
            for path in _untracked_paths(repository_service=repository_service)
        ]
        if include_untracked
        else [],
        include_untracked=include_untracked,
    )


async def plan_clear_repository(
    context: CLIContext, repository: RepositoryName, include_untracked: bool = False
) -> RepositoryClearPlan:
    async with _loaded_repository(context=context, repository=repository) as service:
        return _clear_plan(
            repository_service=service,
            repository=repository,
            include_untracked=include_untracked,
        )


async def clear_repository(
    context: CLIContext,
    repository: RepositoryName,
    include_untracked: bool = False,
    dry_run: bool = False,
) -> RepositoryClearResult:
    async with _loaded_repository(context=context, repository=repository) as service:
        plan = _clear_plan(
            repository_service=service,
            repository=repository,
            include_untracked=include_untracked,
        )
        paths = []
        failures = []
        if include_untracked:
            for path in plan.untracked_paths:
                try:
                    paths.append(
                        resolve_untracked_path(
                            repository_service=service, relative_path=path
                        )
                    )
                except CLIUsageError as error:
                    failures.append(ItemFailure(identifier=path, error=str(error)))
        batch = await _delete_targets(
            repository_service=service,
            resource_ids=plan.tracked_ids + plan.missing_ids,
            untracked_paths=paths,
            dry_run=dry_run,
        )
        return RepositoryClearResult(
            repository=repository,
            tracked_ids=plan.tracked_ids,
            missing_ids=plan.missing_ids,
            untracked_paths=plan.untracked_paths,
            include_untracked=include_untracked,
            dry_run=dry_run,
            successes=batch.successes,
            failures=failures + batch.failures,
        )
