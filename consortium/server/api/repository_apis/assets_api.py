import os
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Form
from fastapi.responses import FileResponse
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.repository_models import AssetModel, AssetSort
from consortium.api.models.request_body_models import (
    UpdateRepositoryResourceRequestBodyModel,
)
from consortium.framework.object_exceptions import (
    repository_object_exceptions as obj_excs,
)
from consortium.framework.service_exceptions import (
    repository_service_exceptions as svc_excs,
)
from consortium.framework.service_exceptions.user_accounts_service_exceptions import (
    UserAccountsDatabaseError,
)
from consortium.server.exceptions.api_exceptions import (
    repository_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    BadRequestError,
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.request_body_models import UploadAssetRequestBodyModel
from consortium.server.models.union_response_models import (
    AssetUploadArchiveFormatErrorResponse,
    RepositoryDownloadServerErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_dependencies import (
    CollectionQuery,
    Services,
    get_current_user,
    requires,
)
from consortium.server.utils.http_utils import create_repository_download_response

router = APIRouter(
    prefix="/api/assets",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Assets"],
)

# The archive format that each accepted file extension is unpacked as.
_ARCHIVE_FILE_FORMATS: dict[str, Literal["zip", "tar", "gztar", "bztar", "xztar"]] = {
    ".zip": "zip",
    ".tar": "tar",
    ".tar.gz": "gztar",
    ".tar.bz2": "bztar",
    ".tar.xz": "xztar",
}
_resource_not_found_error = (
    api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.ResourceNotFoundError(
            resource_id="<resource_id>",
        ),
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_ASSETS)],
    responses={
        200: {"model": list[AssetModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Assets",
    description=(
        "List metadata for assets in the repository. They can be filtered, searched "
        "by name and description, sorted and paged."
    ),
)
async def get_all_assets(
    services: Services,
    collection_query: CollectionQuery,
    user_account_id: UUID4 | None = None,
    sort: AssetSort = "datetime_created",
) -> list[AssetModel]:
    try:
        assets = services.assets.get_all(
            user_account_id=user_account_id,
            ids=collection_query.ids,
            id_prefix=collection_query.id_prefix,
            search=collection_query.search,
            sort=sort,
            limit=collection_query.limit,
            offset=collection_query.offset,
        )
        serialized_assets = await services.assets.serialize_assets(assets=assets)
    except UserAccountsDatabaseError:
        raise InternalServerError() from None

    return [AssetModel.model_validate(asset) for asset in serialized_assets]


@router.get(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.READ_ASSET)],
    responses={
        200: {"model": AssetModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Asset By Resource ID",
    description="Return metadata for the specified asset.",
)
async def get_asset(
    resource_id: UUID4,
    services: Services,
) -> AssetModel:
    try:
        asset = services.assets.get(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AssetModel.model_validate(await asset.to_json())


@router.delete(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.DELETE_ASSET)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Asset By Resource ID",
    description="Delete the specified asset from the repository.",
)
async def delete_asset(
    resource_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.assets.delete(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RepositoryDatabaseError:
        raise InternalServerError() from None


@router.patch(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.UPDATE_ASSET)],
    responses={
        200: {"model": AssetModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Update Asset By Resource ID",
    description="Update the name or description of the specified asset.",
)
async def update_asset(
    resource_id: UUID4,
    services: Services,
    update_repository_resource_request_body: UpdateRepositoryResourceRequestBodyModel,
) -> AssetModel:
    try:
        asset = await services.assets.update(
            resource_id=str(resource_id),
            name=update_repository_resource_request_body.name,
            description=update_repository_resource_request_body.description,
        )
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RepositoryDatabaseError:
        raise InternalServerError() from None

    return AssetModel.model_validate(await asset.to_json())


@router.get(
    "/{resource_id}/download",
    dependencies=[requires(UserPermissions.DOWNLOAD_ASSET)],
    response_class=FileResponse,
    responses={
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
        500: {"model": RepositoryDownloadServerErrorResponse},
    },
    summary="Download Asset By Resource ID",
    description="Download the specified asset as a file, or as a ZIP archive for a directory.",
)
def download_asset(
    resource_id: UUID4,
    services: Services,
) -> FileResponse:
    # Not async: packing a directory blocks, so FastAPI must run this in a worker thread.
    try:
        asset = services.assets.get(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return create_repository_download_response(resource=asset)


@router.post(
    "",
    dependencies=[requires(UserPermissions.UPLOAD_ASSET)],
    status_code=201,
    responses={
        201: {"model": AssetModel},
        400: {"model": BadRequestError().to_pydantic_model()},
        415: {"model": AssetUploadArchiveFormatErrorResponse},
    },
    summary="Upload Asset",
    description="Upload a file or directory archive to the assets repository.",
)
async def upload_asset(
    services: Services,
    uploading_user: Annotated[User, Depends(get_current_user)],
    upload_asset_request_body: Annotated[UploadAssetRequestBodyModel, Form()],
) -> AssetModel:
    file = upload_asset_request_body.file
    name = upload_asset_request_body.name or file.filename
    description = upload_asset_request_body.description or ""

    try:
        if upload_asset_request_body.is_directory:
            archive_file_extension = (
                upload_asset_request_body.directory_archive_file_format
                or _get_archive_file_extension(filename=file.filename)
            )
            asset = await services.assets.create_directory(
                content=file.file,
                archive_file_format=_ARCHIVE_FILE_FORMATS[archive_file_extension],
                name=name,
                description=description,
                user_account_id=uploading_user.user_account_id,
            )
        else:
            asset = await services.assets.create_file(
                content=file.file,
                name=name,
                description=description,
                user_account_id=uploading_user.user_account_id,
            )
    except obj_excs.InvalidRepositoryDirectoryArchiveFileFormatError as exc:
        raise api_excs.InvalidRepositoryDirectoryArchiveFileFormatError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RepositoryDatabaseError:
        raise InternalServerError() from None

    return AssetModel.model_validate(await asset.to_json())


def _get_archive_file_extension(filename: str | None) -> str:
    # A file part of a multipart form can be sent without a filename.
    if filename is None:
        raise api_excs.RepositoryDirectoryArchiveFileFormatNotSpecifiedError
    # `os.path.splitext` keeps the leading period on the extension.
    stem, file_extension = os.path.splitext(filename)
    if not file_extension:
        raise api_excs.RepositoryDirectoryArchiveFileFormatNotSpecifiedError
    # A compressed tar archive has two extensions, such as `.tar.gz`.
    if file_extension in (".gz", ".bz2", ".xz") and os.path.splitext(stem)[1] == ".tar":
        return f".tar{file_extension}"
    if file_extension not in (".zip", ".tar"):
        raise api_excs.RepositoryDirectoryFileNotArchiveFileError(
            file_extension=file_extension
        )
    return file_extension
