from fastapi import APIRouter

from consortium.api.models.enums import UserPermissions
from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.server.api.server_mappers import (
    release_to_model,
    server_config_to_model,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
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
    return release_to_model(release=services.release_service.release)


@router.get(
    "/config",
    dependencies=[requires(UserPermissions.READ_SERVER_CONFIG)],
    responses={
        200: {"model": ServerConfigResponseModel},
    },
    summary="Get Server Configuration",
    description="Return the active server configuration.",
)
async def get_server_config(
    services: Services,
) -> ServerConfigResponseModel:
    return server_config_to_model(
        server_config=services.server_config_service.server_config
    )
