from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.request_body_models import (
    UpdateDisplayNameRequestBodyModel,
)
from consortium.api.models.user_models import UserModel, UserSort
from consortium.framework.service_exceptions import (
    users_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import users_api_exceptions as api_excs
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.union_response_models import (
    RequestValidationErrorResponse,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_dependencies import (
    CollectionQuery,
    Services,
    get_current_user,
    requires,
)

router = APIRouter(
    prefix="/api/users",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Users"],
)

_user_not_found_error = api_excs.UserNotFoundError(user_id="<user_id>")


@router.get(
    "/me",
    dependencies=[requires(UserPermissions.READ_OWN_USER)],
    responses={200: {"model": UserModel}},
    summary="Get Own User",
    description="Return the current user session.",
)
async def get_own_user(
    user: Annotated[User, Depends(get_current_user)],
) -> UserModel:
    return UserModel(**user.to_json())


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_USERS)],
    responses={
        200: {"model": list[UserModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Users",
    description=(
        "List active user sessions. They can be filtered, searched by username and "
        "display name, sorted and paged."
    ),
)
async def get_all_users(
    services: Services,
    collection_query: CollectionQuery,
    user_account_id: UUID4 | None = None,
    sort: UserSort = "datetime_connected",
) -> list[UserModel]:
    users = services.users.get_all(
        user_account_id=user_account_id,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [UserModel(**user.to_json()) for user in users]


@router.get(
    "/{user_id}",
    dependencies=[requires(UserPermissions.READ_USER)],
    responses={
        200: {"model": UserModel},
        404: {"model": _user_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get User By ID",
    description="Return the specified user session.",
)
async def get_user(
    user_id: UUID4,
    services: Services,
) -> UserModel:
    try:
        user = services.users.get(user_id=str(user_id))
    except svc_excs.UserIDNotFoundError:
        raise api_excs.UserNotFoundError(
            user_id=str(user_id),
        ) from None

    return UserModel(**user.to_json())


@router.post(
    "/{user_id}/logout",
    dependencies=[requires(UserPermissions.LOGOUT_USER)],
    responses={
        204: {},
        404: {"model": _user_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    status_code=204,
    summary="Log Out User",
    description="End the specified user session and invalidate its token.",
)
async def logout_user(
    user_id: UUID4,
    services: Services,
) -> None:
    try:
        services.users.delete(user_id=str(user_id))
    except svc_excs.UserIDNotFoundError:
        raise api_excs.UserNotFoundError(user_id=str(user_id)) from None


@router.patch(
    "/me",
    dependencies=[requires(UserPermissions.UPDATE_OWN_USER)],
    responses={
        200: {"model": UserModel},
        404: {"model": _user_not_found_error.to_pydantic_model()},
    },
    summary="Update Own Display Name",
    description="Update the display name of the current user session.",
)
async def update_own_user(
    update_display_name_request_body: UpdateDisplayNameRequestBodyModel,
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> UserModel:
    display_name = update_display_name_request_body.display_name

    try:
        updated_user = services.users.update(
            user_id=str(user.user_id),
            display_name=display_name,
        )
    except svc_excs.UserIDNotFoundError:
        # This should never happen since the user is updating their own display name
        raise api_excs.UserNotFoundError(
            user_id=str(user.user_id),
        ) from None

    return UserModel(**updated_user.to_json())


@router.patch(
    "/{user_id}",
    dependencies=[requires(UserPermissions.UPDATE_USER)],
    responses={
        200: {"model": UserModel},
        404: {"model": _user_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Update User Display Name",
    description="Update the display name of the specified user session.",
)
async def update_user(
    user_id: UUID4,
    update_display_name_request_body: UpdateDisplayNameRequestBodyModel,
    services: Services,
) -> UserModel:
    display_name = update_display_name_request_body.display_name

    try:
        user = services.users.update(
            user_id=str(user_id),
            display_name=display_name,
        )
    except svc_excs.UserIDNotFoundError:
        raise api_excs.UserNotFoundError(
            user_id=str(user_id),
        ) from None

    return UserModel(**user.to_json())
