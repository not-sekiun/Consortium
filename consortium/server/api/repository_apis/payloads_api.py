from fastapi import APIRouter
from fastapi.responses import FileResponse
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.repository_models import PayloadModel, PayloadSort
from consortium.api.models.request_body_models import (
    UpdateRepositoryResourceRequestBodyModel,
)
from consortium.framework.service_exceptions import (
    repository_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    repository_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.api_exceptions.pydantic_validation_api_exceptions import (
    InvalidUUIDError,
)
from consortium.server.models.union_response_models import (
    RepositoryDownloadServerErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import CollectionQuery, Services, requires
from consortium.server.utils.http_utils import create_repository_download_response

router = APIRouter(
    prefix="/api/payloads",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Payloads"],
)

_resource_not_found_error = (
    api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.ResourceNotFoundError(
            resource_id="<resource_id>",
        ),
    )
)
_invalid_uuid_error = InvalidUUIDError(
    resource_name="resource", uuid_value="<uuid_value>"
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_PAYLOADS)],
    responses={
        200: {"model": list[PayloadModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Payloads",
    description=(
        "List metadata for payloads in the repository. They can be filtered, "
        "searched by name and description, sorted and paged."
    ),
)
async def get_all_payloads(
    services: Services,
    collection_query: CollectionQuery,
    agent_type: str | None = None,
    sort: PayloadSort = "datetime_created",
) -> list[PayloadModel]:
    payloads = services.payloads.get_all(
        agent_type=agent_type,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [
        PayloadModel.model_validate(await payload.to_json()) for payload in payloads
    ]


@router.get(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.READ_PAYLOAD)],
    responses={
        200: {"model": PayloadModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {
            "model": _invalid_uuid_error.to_pydantic_model(),
        },
    },
    summary="Get Payload By Resource ID",
    description="Return metadata for the specified payload.",
)
async def get_payload(
    resource_id: UUID4,
    services: Services,
) -> PayloadModel:
    try:
        payload = services.payloads.get(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return PayloadModel.model_validate(await payload.to_json())


@router.delete(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.DELETE_PAYLOAD)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {
            "model": _invalid_uuid_error.to_pydantic_model(),
        },
    },
    summary="Delete Payload By Resource ID",
    description="Delete the specified payload from the repository.",
)
async def delete_payload(
    resource_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.payloads.delete(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RepositoryDatabaseError:
        raise InternalServerError() from None


@router.patch(
    "/{resource_id}",
    dependencies=[requires(UserPermissions.UPDATE_PAYLOAD)],
    responses={
        200: {"model": PayloadModel},
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Update Payload By Resource ID",
    description="Update the name or description of the specified payload.",
)
async def update_payload(
    resource_id: UUID4,
    services: Services,
    update_repository_resource_request_body: UpdateRepositoryResourceRequestBodyModel,
) -> PayloadModel:
    # Only the name and description can be changed over the REST API. The service can also
    # rebuild the payload's `data`, but that is deliberately not offered here.
    try:
        payload = await services.payloads.update(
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

    return PayloadModel.model_validate(await payload.to_json())


@router.get(
    "/{resource_id}/download",
    dependencies=[requires(UserPermissions.DOWNLOAD_PAYLOAD)],
    response_class=FileResponse,
    responses={
        404: {
            "model": _resource_not_found_error.to_pydantic_model(),
        },
        422: {
            "model": _invalid_uuid_error.to_pydantic_model(),
        },
        500: {"model": RepositoryDownloadServerErrorResponse},
    },
    summary="Download Payload By Resource ID",
    description="Download the specified payload as a file, or as a ZIP archive for a directory.",
)
def download_payload(
    resource_id: UUID4,
    services: Services,
) -> FileResponse:
    # Not async: packing a directory blocks, so FastAPI must run this in a worker thread.
    try:
        payload = services.payloads.get(resource_id=str(resource_id))
    except svc_excs.ResourceNotFoundError as exc:
        raise api_excs.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return create_repository_download_response(resource=payload)
