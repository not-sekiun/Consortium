from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.remote_provider_models import (
    RemoteProviderModel,
    RemoteProviderSummaryModel,
)
from consortium.server.api.mappers import (
    remote_provider_session_to_model,
    remote_provider_session_to_summary_model,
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
from consortium.server.server_dependencies import Services, requires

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
            session_id="<session_id>"
        ),
    )
)


@router.get(
    "/all",
    dependencies=[requires(UserPermissions.READ_ALL_REMOTE_PROVIDERS)],
    responses={
        200: {"model": list[RemoteProviderSummaryModel]},
    },
    summary="Get All Remote Providers",
    description="List all connected remote providers, without their full details.",
)
async def get_all_remote_providers(
    services: Services,
) -> list[RemoteProviderSummaryModel]:
    return [
        remote_provider_session_to_summary_model(session=session)
        for session in services.remote_providers_service.get_all_remote_provider_sessions()
    ]


@router.get(
    "/{session_id}",
    dependencies=[requires(UserPermissions.READ_REMOTE_PROVIDER_BY_SESSION_ID)],
    responses={
        200: {"model": RemoteProviderModel},
        404: {"model": _remote_provider_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Remote Provider By Session ID",
    description=(
        "Return the specified connected remote provider and its registered agent "
        "templates."
    ),
)
async def get_remote_provider_by_session_id(
    session_id: UUID4,
    services: Services,
) -> RemoteProviderModel:
    try:
        session = (
            services.remote_providers_service.get_remote_provider_session_by_session_id(
                session_id=session_id
            )
        )
    except svc_excs.RemoteProviderNotFoundError as exc:
        raise api_excs.RemoteProviderNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None

    return remote_provider_session_to_model(session=session)
