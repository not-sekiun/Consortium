from fastapi import APIRouter

from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.server_models import ReleaseModel, ServerConfigModel
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server_dependencies import Services, requires

router = APIRouter(
    prefix="/api/server",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Server"],
)


@router.get(
    "/release",
    dependencies=[requires(UserPermissions.READ_SERVER_RELEASE)],
    responses={
        200: {"model": ReleaseModel},
    },
    summary="Get Server Release",
    description="Return the server version, release codename, and release date and time.",
)
async def get_server_release(
    services: Services,
) -> ReleaseModel:
    return services.release_service.release


@router.get(
    "/config",
    dependencies=[requires(UserPermissions.READ_SERVER_CONFIG)],
    responses={
        200: {"model": ServerConfigModel},
    },
    summary="Get Server Configuration",
    description="Return the active server configuration.",
)
async def get_server_config(
    services: Services,
) -> ServerConfigModel:
    return services.server_config_service.server_config
