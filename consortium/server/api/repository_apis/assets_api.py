from fastapi import APIRouter
from fastapi.responses import FileResponse

from consortium.server.api.repository_apis._repository_api_factory import (
    create_delete_resource_by_resource_id_endpoint,
    create_download_resource_by_resource_id_endpoint,
    create_get_all_resources_endpoint,
    create_get_resource_by_resource_id_endpoint,
    create_update_resource_by_resource_id_endpoint,
    create_upload_resource_endpoint,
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
from consortium.server.exceptions.service_exceptions import (
    repository_service_exceptions as svc_excs,
)
from consortium.server.models.repository_models import AssetModel
from consortium.server.models.union_response_models import (
    AssetUploadArchiveFormatErrorResponse,
    RepositoryDownloadServerErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server_dependencies import requires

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


def _get_assets_service(services):
    return services.assets_service


_resource_not_found_error = (
    api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.ResourceNotFoundError(
            resource_id="<resource_id>",
        ),
    )
)
router.add_api_route(
    path="/all",
    endpoint=create_get_all_resources_endpoint(
        get_service=_get_assets_service,
        get_all_resources_method_name="get_all_assets",
        response_model_class=AssetModel,
    ),
    methods=["GET"],
    dependencies=[requires(UserPermissions.READ_ALL_ASSETS)],
    responses={
        200: {"model": list[AssetModel]},
    },
    name="get_all_assets",
    summary="Get All Assets",
    description="List metadata for all assets in the repository.",
)
router.add_api_route(
    path="/{resource_id}",
    endpoint=create_get_resource_by_resource_id_endpoint(
        get_service=_get_assets_service,
        get_resource_by_resource_id_method_name="get_asset_by_resource_id",
        response_model_class=AssetModel,
    ),
    methods=["GET"],
    dependencies=[requires(UserPermissions.READ_ASSET_BY_ASSET_ID)],
    responses={
        200: {"model": AssetModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    name="get_asset_by_resource_id",
    summary="Get Asset By Resource ID",
    description="Return metadata for the specified asset.",
)
router.add_api_route(
    path="/{resource_id}",
    endpoint=create_delete_resource_by_resource_id_endpoint(
        get_service=_get_assets_service,
        delete_resource_by_resource_id_method_name="delete_asset_by_resource_id",
    ),
    methods=["DELETE"],
    dependencies=[requires(UserPermissions.DELETE_ASSET_BY_ASSET_ID)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    name="delete_asset_by_resource_id",
    summary="Delete Asset By Resource ID",
    description="Delete the specified asset from the repository.",
)
router.add_api_route(
    path="/{resource_id}",
    endpoint=create_update_resource_by_resource_id_endpoint(
        get_service=_get_assets_service,
        update_resource_by_resource_id_method_name="update_asset_by_resource_id",
        response_model_class=AssetModel,
    ),
    methods=["PATCH"],
    dependencies=[requires(UserPermissions.UPDATE_ASSET_BY_ASSET_ID)],
    responses={
        200: {"model": AssetModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    name="update_asset_by_resource_id",
    summary="Update Asset By Resource ID",
    description="Update the name or description of the specified asset.",
)
router.add_api_route(
    path="/download/{resource_id}",
    endpoint=create_download_resource_by_resource_id_endpoint(
        get_service=_get_assets_service,
        get_resource_by_resource_id_method_name="get_asset_by_resource_id",
    ),
    methods=["GET"],
    dependencies=[requires(UserPermissions.DOWNLOAD_ASSETS)],
    response_class=FileResponse,
    responses={
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
        500: {"model": RepositoryDownloadServerErrorResponse},
    },
    name="download_asset_by_resource_id",
    summary="Download Asset By Resource ID",
    description="Download the specified asset as a file, or as a ZIP archive for a directory.",
)
router.add_api_route(
    path="/upload",
    endpoint=create_upload_resource_endpoint(
        get_service=_get_assets_service,
        create_file_method_name="create_asset_file",
        create_directory_method_name="create_asset_directory",
        response_model_class=AssetModel,
    ),
    methods=["POST"],
    dependencies=[requires(UserPermissions.UPLOAD_ASSETS)],
    responses={
        200: {"model": AssetModel},
        400: {"model": BadRequestError().to_pydantic_model()},
        415: {"model": AssetUploadArchiveFormatErrorResponse},
    },
    name="upload_asset",
    summary="Upload Asset",
    description="Upload a file or directory archive to the assets repository.",
)
