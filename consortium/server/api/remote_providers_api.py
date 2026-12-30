from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.server.api.mappers import (
    remote_provider_to_model,
    remote_provider_to_summary_model,
)
from consortium.server.exceptions.api_exceptions import (
    remote_providers_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.service_exceptions import (
    remote_providers_service_exceptions as svc_excs,
)
from consortium.server.models.union_response_models import (
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import CollectionQuery, Services, requires

router = APIRouter(
    prefix="/api/remote-providers",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Remote Providers"],
)

_remote_provider_not_found_error = (
    api_excs.RemoteProviderNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.RemoteProviderNotFoundError(
            provider_id="<provider_id>"
        ),
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_REMOTE_PROVIDERS)],
    responses={
        200: {"model": list[RemoteProviderSummaryModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Remote Providers",
    description=(
        "List connected remote providers, without their full details, in the order "
        "they connected. They can be filtered by ID, searched by provider name and "
        "paged."
    ),
)
async def get_all_remote_providers(
    services: Services,
    collection_query: CollectionQuery,
) -> list[RemoteProviderSummaryModel]:
    remote_providers = services.remote_providers.get_all(
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [
        remote_provider_to_summary_model(remote_provider=remote_provider)
        for remote_provider in remote_providers
    ]


@router.get(
    "/{provider_id}",
    dependencies=[requires(UserPermissions.READ_REMOTE_PROVIDER)],
    responses={
        200: {"model": RemoteProviderModel},
        404: {"model": _remote_provider_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Remote Provider By Provider ID",
    description=(
        "Return the specified connected remote provider and its registered templates."
    ),
)
async def get_remote_provider(
    provider_id: UUID4,
    services: Services,
) -> RemoteProviderModel:
    try:
        remote_provider = services.remote_providers.get(provider_id=provider_id)
    except svc_excs.RemoteProviderNotFoundError as exc:
        raise api_excs.RemoteProviderNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None

    return remote_provider_to_model(remote_provider=remote_provider)
