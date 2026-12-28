from typing import Annotated

from fastapi import APIRouter, Depends

from consortium.server.exceptions.api_exceptions.http_exceptions import (
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_dependencies import (
    Services,
    get_current_user,
)

router = APIRouter(
    prefix="/api/logout",
    responses={
        401: {"description": "Unauthorized"},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Logout"],
)


@router.post(
    "",
    responses={204: {}},
    status_code=204,
    summary="Log Out",
    description="End the current user session and invalidate its token.",
)
async def logout_from_server(
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> None:
    services.users_service.delete_user_by_user_id(user_id=user.user_id)
