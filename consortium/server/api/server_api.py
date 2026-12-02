from typing import Annotated

from fastapi import APIRouter, Depends, Request

from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.server_models import ReleaseModel, ServerConfigModel
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server_dependencies import AuthorizeUserRequest, Services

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
    responses={
        200: {"model": ReleaseModel},
    },
)
async def get_server_release(
    services: Services,
    _: Annotated[
        None,
        Depends(AuthorizeUserRequest(UserPermissions.READ_SERVER_RELEASE)),
    ],
) -> ReleaseModel:
    return services.release_service.release


@router.get(
    "/config",
    responses={
        200: {"model": ServerConfigModel},
    },
)
async def get_server_config(
    request: Request,
    _: Annotated[
        None,
        Depends(AuthorizeUserRequest(UserPermissions.READ_SERVER_CONFIG)),
    ],
) -> ServerConfigModel:
    return request.app.state.server.server_config
