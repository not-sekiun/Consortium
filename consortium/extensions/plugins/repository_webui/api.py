import asyncio
import mimetypes
import os
import pathlib
import shutil
import tempfile
import zipfile
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import quote

import jwt
from fastapi import (
    Depends,
    FastAPI,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from pydantic import UUID4, BaseModel, Field
from starlette.background import BackgroundTask

from consortium.api.models.enums import UserPermissions
from consortium.extensions.plugins.repository_webui.previews import (
    ArchiveInspectionError,
    InvalidSubpathError,
    detect_file_info,
    list_archive_entries,
    list_directory_entries,
    read_archive_entry_bytes,
    read_hex_preview,
    read_text_preview,
    resolve_subpath,
    sanitize_filename,
)
from consortium.server.exceptions.service_exceptions.repository_service_exceptions import (
    ResourceNotFoundError,
)
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)
from consortium.server.server_services import ServerServices

RepositoryKind = Literal["assets", "artifacts", "payloads"]

MAX_FOLDER_UPLOAD_FILES = 2000
MAX_BATCH_DOWNLOAD_ITEMS = 200

_PREVIEW_SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "Content-Security-Policy": "sandbox",
    "Cache-Control": "private, no-store",
}


@dataclass(frozen=True)
class _RepoSpec:
    kind: RepositoryKind
    service_attr: str
    get_all_method: str
    get_one_method: str
    read_all_permission: UserPermissions
    read_one_permission: UserPermissions
    download_permission: UserPermissions
    update_permission: UserPermissions
    delete_permission: UserPermissions
    upload_permission: UserPermissions | None = None


_REPO_SPECS: dict[RepositoryKind, _RepoSpec] = {
    "assets": _RepoSpec(
        kind="assets",
        service_attr="assets_service",
        get_all_method="get_all_assets",
        get_one_method="get_asset_by_resource_id",
        read_all_permission=UserPermissions.READ_ALL_ASSETS,
        read_one_permission=UserPermissions.READ_ASSET_BY_ASSET_ID,
        download_permission=UserPermissions.DOWNLOAD_ASSETS,
        update_permission=UserPermissions.UPDATE_ASSET_BY_ASSET_ID,
        delete_permission=UserPermissions.DELETE_ASSET_BY_ASSET_ID,
        upload_permission=UserPermissions.UPLOAD_ASSETS,
    ),
    "artifacts": _RepoSpec(
        kind="artifacts",
        service_attr="artifacts_service",
        get_all_method="get_all_artifacts",
        get_one_method="get_artifact_by_resource_id",
        read_all_permission=UserPermissions.READ_ALL_ARTIFACTS,
        read_one_permission=UserPermissions.READ_ARTIFACT_BY_ARTIFACT_ID,
        download_permission=UserPermissions.DOWNLOAD_ARTIFACTS,
        update_permission=UserPermissions.UPDATE_ARTIFACT_BY_ARTIFACT_ID,
        delete_permission=UserPermissions.DELETE_ARTIFACT_BY_ARTIFACT_ID,
    ),
    "payloads": _RepoSpec(
        kind="payloads",
        service_attr="payloads_service",
        get_all_method="get_all_payloads",
        get_one_method="get_payload_by_resource_id",
        read_all_permission=UserPermissions.READ_ALL_PAYLOADS,
        read_one_permission=UserPermissions.READ_PAYLOAD_BY_PAYLOAD_ID,
        download_permission=UserPermissions.DOWNLOAD_PAYLOADS,
        update_permission=UserPermissions.UPDATE_PAYLOAD_BY_PAYLOAD_ID,
        delete_permission=UserPermissions.DELETE_PAYLOAD_BY_PAYLOAD_ID,
    ),
}


class BatchDownloadRequest(BaseModel):
    resource_ids: list[UUID4] = Field(min_length=1, max_length=MAX_BATCH_DOWNLOAD_ITEMS)


def _content_disposition(filename: str, *, attachment: bool) -> str:
    safe_ascii = (
        filename.encode("ascii", errors="ignore").decode("ascii").replace('"', "_")
        or "resource"
    )
    quoted_utf8 = quote(filename, safe="")
    kind = "attachment" if attachment else "inline"
    return f"{kind}; filename=\"{safe_ascii}\"; filename*=UTF-8''{quoted_utf8}"


def _describe_resource_file(resource: Any) -> dict[str, Any]:
    if not resource.exists_on_disk:
        return {
            "mime_type": "application/octet-stream",
            "preview_kind": "missing",
            "category": "missing",
            "language": None,
            "signature": "Missing on disk",
            "archive_format": None,
        }
    if resource.is_directory:
        try:
            child_count = sum(1 for _ in os.scandir(resource.path))
        except OSError:
            child_count = 0
        return {
            "mime_type": "inode/directory",
            "preview_kind": "directory",
            "category": "directory",
            "language": None,
            "signature": f"Directory ({child_count} item{'s' if child_count != 1 else ''})",
            "archive_format": None,
            "item_count": child_count,
        }
    return detect_file_info(resource.path, resource.name)


async def _serialize_resource(
    resource: Any,
    *,
    include_checksum: bool = False,
    force_checksum_refresh: bool = False,
) -> dict[str, Any]:
    if include_checksum and resource.exists_on_disk:
        await asyncio.to_thread(
            resource.compute_md5_checksum,
            force_checksum_refresh,
        )
    payload = await resource.to_json(
        include_checksum=include_checksum,
        force_checksum_refresh=False,
    )
    file_info = await asyncio.to_thread(_describe_resource_file, resource)
    return {
        **payload,
        "file_info": file_info,
    }


def _resolve_target_file(
    resource: Any,
    subpath: str,
    *,
    expect_file: bool = True,
) -> tuple[pathlib.Path, str]:
    if not resource.exists_on_disk:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Resource content is missing on disk.",
        )
    if resource.is_directory:
        if not subpath:
            if expect_file:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="A file subpath is required to preview a directory resource.",
                )
            return resource.path.resolve(strict=True), resource.name
        try:
            target = resolve_subpath(resource.path, subpath)
        except InvalidSubpathError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None
        except FileNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Requested file was not found in directory resource.",
            ) from None
        if expect_file and target.is_dir():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Requested path is a directory, not a file.",
            )
        return target, target.name

    if subpath:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Subpaths are only valid for directory resources.",
        )
    return resource.path, resource.name


def _validate_upload_relative_path(raw_path: str) -> pathlib.PurePosixPath:
    if not raw_path or "\x00" in raw_path:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid relative path in folder upload.",
        )
    normalized = raw_path.replace("\\", "/").lstrip("/")
    parts = [part for part in normalized.split("/") if part]
    if not parts or any(part in (".", "..") or ":" in part for part in parts):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsafe relative path in folder upload: {raw_path!r}",
        )
    return pathlib.PurePosixPath(*parts)


def _deduplicate_name(name: str, used_names: set[str], *, is_directory: bool) -> str:
    candidate = name
    if candidate not in used_names:
        used_names.add(candidate)
        return candidate

    stem, suffix = (candidate, "") if is_directory else os.path.splitext(candidate)
    index = 2
    while True:
        candidate = f"{stem} ({index}){suffix}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
        index += 1


def build_api_app(services: ServerServices) -> FastAPI:
    """Construct the authenticated FastAPI sub-application for the Repository Web UI."""
    app = FastAPI(
        title="Consortium Repository Web UI API",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )

    def get_current_user(request: Request) -> User:
        auth_header = request.headers.get("authorization", "")
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        try:
            decoded = jwt.decode(
                jwt=token,
                key=JSON_WEB_TOKEN_SECRET_KEY,
                algorithms=JSON_WEB_TOKEN_ALGORITHMS,
            )
            access_token = decoded["sub"]
            return services.users_service.get_user_by_access_token(access_token)
        except jwt.PyJWTError, KeyError, UserAccessTokenNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired session token.",
            ) from None

    CurrentUser = Annotated[User, Depends(get_current_user)]

    def has_permission(user: User, permission: UserPermissions) -> bool:
        return services.authorization_service.has_permission(
            role_id=user.role.role_id,
            permission=permission,
        )

    def require_permission(user: User, permission: UserPermissions) -> None:
        if not has_permission(user, permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {permission.value}",
            )

    def get_resource(repo: RepositoryKind, resource_id: UUID4) -> Any:
        spec = _REPO_SPECS[repo]
        service = getattr(services, spec.service_attr)
        getter = getattr(service, spec.get_one_method)
        try:
            return getter(str(resource_id))
        except ResourceNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Resource '{resource_id}' not found in {repo}.",
            ) from None

    @app.get("/session")
    async def get_session(user: CurrentUser) -> dict[str, Any]:
        repo_permissions: dict[str, dict[str, bool]] = {}
        for kind, spec in _REPO_SPECS.items():
            repo_permissions[kind] = {
                "read_all": has_permission(user, spec.read_all_permission),
                "read_one": has_permission(user, spec.read_one_permission),
                "download": has_permission(user, spec.download_permission),
                "update": has_permission(user, spec.update_permission),
                "delete": has_permission(user, spec.delete_permission),
                "upload": (
                    has_permission(user, spec.upload_permission)
                    if spec.upload_permission is not None
                    else False
                ),
            }

        release = services.release_service.release
        return {
            "user": {
                "user_id": str(user.user_id),
                "username": user.username,
                "display_name": user.display_name,
                "role": user.role.name,
            },
            "server": {
                "version": str(release.version),
                "codename": release.codename,
            },
            "permissions": {
                "repositories": repo_permissions,
                "use_events_websocket": has_permission(
                    user, UserPermissions.USE_EVENTS_WEBSOCKET
                ),
            },
        }

    @app.get("/resources/{repo}")
    async def list_resources(
        repo: RepositoryKind,
        user: CurrentUser,
    ) -> list[dict[str, Any]]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.read_all_permission)
        service = getattr(services, spec.service_attr)
        resources = getattr(service, spec.get_all_method)()
        return [await _serialize_resource(resource) for resource in resources]

    @app.get("/resources/{repo}/{resource_id}/inspect")
    async def inspect_resource(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
        include_checksum: bool = False,
        force_checksum_refresh: bool = False,
    ) -> dict[str, Any]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.read_one_permission)
        resource = get_resource(repo, resource_id)

        if not subpath:
            return await _serialize_resource(
                resource,
                include_checksum=include_checksum,
                force_checksum_refresh=force_checksum_refresh,
            )

        target, display_name = _resolve_target_file(
            resource, subpath, expect_file=False
        )
        stat_result = await asyncio.to_thread(target.stat)
        if target.is_dir():
            listing = await asyncio.to_thread(
                list_directory_entries, resource.path, subpath
            )
            child_count = len(listing["entries"])
            file_info: dict[str, Any] = {
                "mime_type": "inode/directory",
                "preview_kind": "directory",
                "category": "directory",
                "language": None,
                "signature": f"Directory ({child_count} item{'s' if child_count != 1 else ''})",
                "archive_format": None,
                "item_count": child_count,
            }
            size = None
        else:
            file_info = await asyncio.to_thread(detect_file_info, target, display_name)
            size = stat_result.st_size

        return {
            "resource_id": str(resource.resource_id),
            "parent_name": resource.name,
            "name": display_name,
            "subpath": subpath.replace("\\", "/").strip("/"),
            "is_directory": target.is_dir(),
            "size": size,
            "exists_on_disk": True,
            "datetime_modified": stat_result.st_mtime,
            "file_info": file_info,
        }

    @app.get("/resources/{repo}/{resource_id}/tree")
    async def get_directory_tree(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
    ) -> dict[str, Any]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.read_one_permission)
        resource = get_resource(repo, resource_id)
        if not resource.is_directory:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Resource is not a directory.",
            )
        if not resource.exists_on_disk:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Directory resource is missing on disk.",
            )
        try:
            listing = await asyncio.to_thread(
                list_directory_entries, resource.path, subpath
            )
        except InvalidSubpathError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None
        except FileNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Subdirectory not found.",
            ) from None

        return {
            "resource_id": str(resource.resource_id),
            "name": resource.name,
            **listing,
        }

    @app.get("/resources/{repo}/{resource_id}/preview/text")
    async def preview_text(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
    ) -> dict[str, Any]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)
        resource = get_resource(repo, resource_id)
        target, display_name = _resolve_target_file(resource, subpath, expect_file=True)
        preview = await asyncio.to_thread(read_text_preview, target)
        file_info = await asyncio.to_thread(detect_file_info, target, display_name)
        return {
            "name": display_name,
            "file_info": file_info,
            **preview,
        }

    @app.get("/resources/{repo}/{resource_id}/preview/hex")
    async def preview_hex(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
        offset: Annotated[int, Query(ge=0)] = 0,
        length: Annotated[int, Query(ge=1, le=16384)] = 4096,
        include_strings: bool = False,
    ) -> dict[str, Any]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)
        resource = get_resource(repo, resource_id)
        target, display_name = _resolve_target_file(resource, subpath, expect_file=True)
        preview = await asyncio.to_thread(
            read_hex_preview,
            target,
            offset,
            length,
            include_strings,
        )
        file_info = await asyncio.to_thread(detect_file_info, target, display_name)
        return {
            "name": display_name,
            "file_info": file_info,
            **preview,
        }

    @app.get("/resources/{repo}/{resource_id}/preview/archive")
    async def preview_archive(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
    ) -> dict[str, Any]:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)
        resource = get_resource(repo, resource_id)
        target, display_name = _resolve_target_file(resource, subpath, expect_file=True)
        try:
            listing = await asyncio.to_thread(
                list_archive_entries, target, display_name
            )
        except ArchiveInspectionError as exc:
            raise HTTPException(
                status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                detail=str(exc),
            ) from None
        return {
            "name": display_name,
            **listing,
        }

    @app.get("/resources/{repo}/{resource_id}/preview/archive-member")
    async def preview_archive_member(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        member: Annotated[str, Query(min_length=1)],
        subpath: str = "",
        download: bool = False,
    ) -> Response:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)
        resource = get_resource(repo, resource_id)
        target, display_name = _resolve_target_file(resource, subpath, expect_file=True)
        try:
            data, filename = await asyncio.to_thread(
                read_archive_entry_bytes,
                target,
                display_name,
                member,
            )
        except FileNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Archive entry not found.",
            ) from None
        except ArchiveInspectionError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from None

        guessed_mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        headers = {
            **_PREVIEW_SECURITY_HEADERS,
            "Content-Disposition": _content_disposition(filename, attachment=download),
        }
        return Response(content=data, media_type=guessed_mime, headers=headers)

    @app.get("/resources/{repo}/{resource_id}/content")
    async def get_resource_content(
        repo: RepositoryKind,
        resource_id: UUID4,
        user: CurrentUser,
        subpath: str = "",
        download: bool = False,
    ) -> FileResponse:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)
        resource = get_resource(repo, resource_id)
        target, display_name = _resolve_target_file(resource, subpath, expect_file=True)
        file_info = await asyncio.to_thread(detect_file_info, target, display_name)
        safe_name = sanitize_filename(display_name, fallback=str(resource_id))
        headers = {
            **_PREVIEW_SECURITY_HEADERS,
            "Content-Disposition": _content_disposition(safe_name, attachment=download),
        }
        return FileResponse(
            path=str(target),
            media_type=file_info["mime_type"],
            headers=headers,
        )

    @app.post("/assets/upload-folder")
    async def upload_asset_folder(
        user: CurrentUser,
        files: Annotated[list[UploadFile], File()],
        relative_paths: Annotated[list[str], Form()],
        name: Annotated[str, Form()] = "",
        description: Annotated[str, Form()] = "",
    ) -> dict[str, Any]:
        require_permission(user, UserPermissions.UPLOAD_ASSETS)
        if not files or len(files) != len(relative_paths):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Files and relative_paths must be non-empty and have matching lengths.",
            )
        if len(files) > MAX_FOLDER_UPLOAD_FILES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Folder upload exceeds the maximum of {MAX_FOLDER_UPLOAD_FILES} files.",
            )

        validated_paths = [_validate_upload_relative_path(p) for p in relative_paths]

        # If every uploaded file shares a single top-level directory segment (standard
        # browser folder drag/input behavior), derive the default asset name from it
        # and strip that outer wrapper so the repository directory matches its contents.
        top_segments = {p.parts[0] for p in validated_paths if len(p.parts) > 1}
        strip_prefix: str | None = None
        if len(top_segments) == 1 and all(len(p.parts) > 1 for p in validated_paths):
            strip_prefix = next(iter(top_segments))

        resolved_name = name.strip() or strip_prefix or "uploaded-folder"

        with tempfile.TemporaryDirectory() as staging_dir:
            staging_root = pathlib.Path(staging_dir).resolve()
            for upload, rel in zip(files, validated_paths, strict=True):
                inner_rel = (
                    pathlib.PurePosixPath(*rel.parts[1:]) if strip_prefix else rel
                )
                dest = (staging_root / pathlib.Path(*inner_rel.parts)).resolve()
                if not dest.is_relative_to(staging_root):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Unsafe relative path in folder upload.",
                    )
                dest.parent.mkdir(parents=True, exist_ok=True)
                with dest.open("wb") as out_file:
                    await asyncio.to_thread(shutil.copyfileobj, upload.file, out_file)

            asset = await services.assets_service.create_asset_directory(
                content=staging_root,
                name=resolved_name,
                description=description.strip(),
                user_account_id=user.user_account_id,
            )

        return await _serialize_resource(asset)

    @app.post("/resources/{repo}/batch-download")
    def batch_download_resources(
        repo: RepositoryKind,
        body: BatchDownloadRequest,
        user: CurrentUser,
    ) -> FileResponse:
        spec = _REPO_SPECS[repo]
        require_permission(user, spec.download_permission)

        resources = [
            get_resource(repo, resource_id) for resource_id in body.resource_ids
        ]
        missing = [str(r.resource_id) for r in resources if not r.exists_on_disk]
        if missing:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"One or more resources are missing on disk: {', '.join(missing)}",
            )

        temp_dir = tempfile.TemporaryDirectory()
        archive_path = pathlib.Path(temp_dir.name) / f"consortium-{repo}.zip"
        used_names: set[str] = set()

        try:
            with zipfile.ZipFile(
                archive_path, mode="w", compression=zipfile.ZIP_DEFLATED
            ) as zf:
                for resource in resources:
                    base_name = sanitize_filename(
                        resource.name, fallback=str(resource.resource_id)
                    )
                    unique_name = _deduplicate_name(
                        base_name,
                        used_names,
                        is_directory=resource.is_directory,
                    )
                    if resource.is_directory:
                        root_path = pathlib.Path(resource.path)
                        has_entries = False
                        for dirpath, dirnames, filenames in os.walk(root_path):
                            rel_dir = pathlib.Path(dirpath).relative_to(root_path)
                            if not dirnames and not filenames:
                                arc_dir = (
                                    f"{unique_name}/"
                                    if rel_dir == pathlib.Path(".")
                                    else f"{unique_name}/{rel_dir.as_posix()}/"
                                )
                                zf.writestr(arc_dir, b"")
                                has_entries = True
                            for fname in filenames:
                                file_path = pathlib.Path(dirpath) / fname
                                rel_file = file_path.relative_to(root_path).as_posix()
                                zf.write(file_path, arcname=f"{unique_name}/{rel_file}")
                                has_entries = True
                        if not has_entries:
                            zf.writestr(f"{unique_name}/", b"")
                    else:
                        zf.write(resource.path, arcname=unique_name)
        except Exception:
            temp_dir.cleanup()
            raise

        return FileResponse(
            path=str(archive_path),
            filename=f"consortium-{repo}.zip",
            media_type="application/zip",
            headers=_PREVIEW_SECURITY_HEADERS,
            background=BackgroundTask(temp_dir.cleanup),
        )

    return app
