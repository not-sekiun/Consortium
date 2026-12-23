from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.repository_models import ArtifactModel
from consortium.api.models.request_body_models import (
    UpdateRepositoryResourceRequestBodyModel,
)
from consortium.server.exceptions.api_exceptions import (
    repository_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.service_exceptions import (
    repository_service_exceptions as svc_excs,
)
from consortium.server.models.union_response_models import (
    RepositoryDownloadServerErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import Services, requires
from consortium.server.utils.http_utils import create_repository_download_response

router = APIRouter(
    prefix="/api/artifacts",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Artifacts"],
)

_resource_not_found_error = (
    api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.ResourceNotFoundError(
            resource_id="<resource_id>",
        ),
    )
)


@router.get(
    "/all",
    dependencies=[requires(UserPermissions.READ_ALL_ARTIFACTS)],
    responses={
        200: {"model": list[ArtifactModel]},
    },
    summary="Get All Artifacts",
    description="List metadata for all artifacts in the repository.",
)
async def get_all_artifacts(services: Services) -> list[ArtifactModel]:
    return [
        ArtifactModel.model_validate(await artifact.to_json())
        for artifact in services.artifacts_service.get_all_artifacts()
    ]


@router.delete(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.DELETE_ARTIFACT_BY_ARTIFACT_ID)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Artifact By Resource ID",
    description="Delete the specified artifact from the repository.",
)
async def delete_artifact_by_resource_id(
    resource_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.artifacts_service.delete_artifact_by_resource_id(
            resource_id=str(resource_id)
        )
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RepositoryDatabaseError:
        raise InternalServerError() from None


@router.get(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.READ_ARTIFACT_BY_ARTIFACT_ID)],
    responses={
        200: {"model": ArtifactModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Artifact By Resource ID",
    description="Return metadata for the specified artifact.",
)
async def get_artifact_by_resource_id(
    resource_id: UUID4,
    services: Services,
) -> ArtifactModel:
    try:
        artifact = services.artifacts_service.get_artifact_by_resource_id(
            resource_id=str(resource_id)
        )
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return ArtifactModel.model_validate(await artifact.to_json())


@router.patch(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.UPDATE_ARTIFACT_BY_ARTIFACT_ID)],
    responses={
        200: {"model": ArtifactModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Update Artifact By Resource ID",
    description="Update the name or description of the specified artifact.",
)
async def update_artifact_by_resource_id(
    resource_id: UUID4,
    services: Services,
    update_repository_resource_request_body: UpdateRepositoryResourceRequestBodyModel,
) -> ArtifactModel:
    # Only the name and description can be changed over the REST API. The service can also
    # rebuild the artifact's `data`, but that is deliberately not offered here.
    try:
        artifact = await services.artifacts_service.update_artifact_by_resource_id(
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

    return ArtifactModel.model_validate(await artifact.to_json())


@router.get(
    "/download/{resource_id}",
    dependencies=[requires(UserPermissions.DOWNLOAD_ARTIFACTS)],
    response_class=FileResponse,
    responses={
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
        500: {"model": RepositoryDownloadServerErrorResponse},
    },
    summary="Download Artifact By Resource ID",
    description="Download the specified artifact as a file, or as a ZIP archive for a directory.",
)
def download_artifact_by_resource_id(
    resource_id: UUID4,
    services: Services,
) -> FileResponse:
    # Not async: packing a directory blocks, so FastAPI must run this in a worker thread.
    try:
        artifact = services.artifacts_service.get_artifact_by_resource_id(
            resource_id=str(resource_id)
        )
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return create_repository_download_response(resource=artifact)
