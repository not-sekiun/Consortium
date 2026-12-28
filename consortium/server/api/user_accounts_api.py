from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.request_body_models import (
    CreateUserAccountRequestBodyModel,
)
from consortium.api.models.request_data_models import (
    UpdateOwnUserAccountRequestDataModel,
    UpdateUserAccountByUserAccountIDRequestDataModel,
)
from consortium.api.models.user_account_models import UserAccountModel
from consortium.framework.service_exceptions import (
    user_accounts_service_exceptions as svc_excs,
)
from consortium.server.api.mappers import user_account_to_model
from consortium.server.exceptions.api_exceptions import (
    user_accounts_api_exceptions as api_excs,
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
    OwnUserAccountUpdateValidationErrorResponse,
    RequestValidationErrorResponse,
    UserAccountCreationValidationErrorResponse,
    UserAccountUpdateValidationErrorResponse,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_dependencies import (
    Services,
    get_current_user,
    requires,
)

router = APIRouter(
    prefix="/api/user-accounts",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["User Accounts"],
)

_user_account_not_found_error = api_excs.UserAccountNotFoundError(
    user_account_id="<user_account_id>",
)
_user_account_authentication_error = api_excs.UserAccountAuthenticationError()
_user_account_username_already_exists_error_during_creation = api_excs.UserAccountUsernameAlreadyExistsError.from_consortium_exception(
    consortium_exception=svc_excs.UserAccountUsernameAlreadyExistsError._during_user_account_creation(
        username="<username>",
    ),
)
_invalid_uuid_error = InvalidUUIDError(
    resource_name="user account", uuid_value="<uuid_value>"
)


def _revoke_other_account_sessions(
    users_service,
    user_account_id,
    excluded_user_id,
) -> None:
    for active_user in users_service.get_users_by_user_account_id(
        user_account_id=user_account_id,
    ):
        if active_user.user_id == excluded_user_id:
            continue
        users_service.delete_user_by_user_id(
            user_id=active_user.user_id,
        )


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_USER_ACCOUNTS)],
    responses={
        200: {"model": list[UserAccountModel]},
    },
    summary="Get All User Accounts",
    description="List all server user accounts.",
)
async def get_all_user_accounts(
    services: Services,
) -> list[UserAccountModel]:
    try:
        user_accounts = await services.user_accounts_service.get_all_user_accounts()
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    return [
        user_account_to_model(user_account=user_account)
        for user_account in user_accounts
    ]


@router.get(
    "/me",
    dependencies=[requires(UserPermissions.READ_OWN_USER_ACCOUNT)],
    responses={
        200: {"model": UserAccountModel},
        404: {
            "model": _user_account_not_found_error.to_pydantic_model(),
        },
    },
    summary="Get Own User Account",
    description="Return the user account associated with the current session.",
)
async def get_own_user_account(
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> UserAccountModel:
    # The current session is a user session that is not backed by a user account. User
    # sessions can be created independently of any user account or be linked to an
    # existing server user account (`users_service.create_user`). This is intentional
    # as it allows plugins to implement custom login flows.
    if user.user_account_id is None:
        raise api_excs.UserAccountNotFoundError(user_account_id="")
    user_account_id = str(user.user_account_id)
    try:
        user_account = (
            await services.user_accounts_service.get_user_account_by_user_account_id(
                user_account_id=user_account_id,
            )
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=user_account_id,
        ) from None
    return user_account_to_model(user_account=user_account)


@router.get(
    "/{user_account_id}",
    dependencies=[requires(UserPermissions.READ_USER_ACCOUNT)],
    responses={
        200: {"model": UserAccountModel},
        404: {
            "model": _user_account_not_found_error.to_pydantic_model(),
        },
        422: {
            "model": _invalid_uuid_error.to_pydantic_model(),
        },
    },
    summary="Get User Account By ID",
    description="Return the specified user account.",
)
async def get_user_account(
    user_account_id: UUID4,
    services: Services,
) -> UserAccountModel:
    try:
        user_account = (
            await services.user_accounts_service.get_user_account_by_user_account_id(
                user_account_id=str(user_account_id),
            )
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=str(user_account_id),
        ) from None
    return user_account_to_model(user_account=user_account)


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_USER_ACCOUNT)],
    status_code=201,
    responses={
        201: {"model": UserAccountModel},
        409: {
            "model": _user_account_username_already_exists_error_during_creation.to_pydantic_model()
        },
        422: {"model": UserAccountCreationValidationErrorResponse},
    },
    summary="Create User Account",
    description="Create and save a user account with the supplied credentials and role.",
)
async def create_user_account(
    create_user_account_request_body: CreateUserAccountRequestBodyModel,
    services: Services,
) -> UserAccountModel:
    username = create_user_account_request_body.username
    password = create_user_account_request_body.password
    role_id = create_user_account_request_body.role_id

    try:
        new_user_account = await services.user_accounts_service.create_user_account(
            username=username,
            password=password,
            role_id=role_id,
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.InvalidUserAccountUsernameError as exc:
        raise api_excs.InvalidUserAccountUsernameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.EmptyUserAccountPasswordError as exc:
        raise api_excs.EmptyUserAccountPasswordError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountPasswordTooLongError as exc:
        raise api_excs.UserAccountPasswordTooLongError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidUserAccountRoleError as exc:
        raise api_excs.InvalidUserAccountRoleError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountUsernameAlreadyExistsError as exc:
        raise api_excs.UserAccountUsernameAlreadyExistsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return user_account_to_model(user_account=new_user_account)


@router.patch(
    "/me",
    dependencies=[requires(UserPermissions.UPDATE_OWN_USER_ACCOUNT)],
    responses={
        200: {"model": UserAccountModel},
        403: {"model": _user_account_authentication_error.to_pydantic_model()},
        404: {
            "model": _user_account_not_found_error.to_pydantic_model(),
        },
        422: {"model": OwnUserAccountUpdateValidationErrorResponse},
    },
    summary="Update Own User Account",
    description="Update your username or password. Changing the password revokes your other sessions.",
)
async def update_own_user_account(
    request_data: UpdateOwnUserAccountRequestDataModel,
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> UserAccountModel:
    # It is possible for the user account to not be found if it was deleted while the
    # user was logged in, or for a user session to not have a backing account.
    if user.user_account_id is None:
        raise api_excs.UserAccountNotFoundError(user_account_id="")
    user_account_id = str(user.user_account_id)
    password_update = request_data.password
    try:
        updated_user_account = (
            await services.user_accounts_service.update_user_account_by_user_account_id(
                user_account_id=user_account_id,
                username=request_data.username,
                password=password_update.new_password
                if password_update is not None
                else None,
                current_password=password_update.old_password
                if password_update is not None
                else None,
            )
        )
    except svc_excs.UserAccountAuthenticationError:
        raise api_excs.UserAccountAuthenticationError() from None
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountUsernameAlreadyExistsError as exc:
        raise api_excs.UserAccountUsernameAlreadyExistsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidUserAccountUsernameError as exc:
        raise api_excs.InvalidUserAccountUsernameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.EmptyUserAccountPasswordError as exc:
        raise api_excs.EmptyUserAccountPasswordError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountPasswordTooLongError as exc:
        raise api_excs.UserAccountPasswordTooLongError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=user_account_id,
        ) from None

    # The service matched old_password against the stored password under the same lock
    # as the write, so the password changed exactly when the new one differs from it.
    if (
        password_update is not None
        and password_update.new_password != password_update.old_password
    ):
        _revoke_other_account_sessions(
            users_service=services.users_service,
            user_account_id=updated_user_account.user_account_id,
            excluded_user_id=user.user_id,
        )

    return user_account_to_model(user_account=updated_user_account)


@router.patch(
    "/{user_account_id}",
    dependencies=[requires(UserPermissions.UPDATE_USER_ACCOUNT)],
    responses={
        200: {"model": UserAccountModel},
        404: {
            "model": _user_account_not_found_error.to_pydantic_model(),
        },
        422: {"model": UserAccountUpdateValidationErrorResponse},
    },
    summary="Update User Account",
    description="Update account credentials or role. Role changes revoke all account sessions; password changes revoke other sessions.",
)
async def update_user_account(
    user_account_id: UUID4,
    request_data: UpdateUserAccountByUserAccountIDRequestDataModel,
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> UserAccountModel:
    try:
        existing_user_account = (
            await services.user_accounts_service.get_user_account_by_user_account_id(
                user_account_id=str(user_account_id),
            )
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=str(user_account_id),
        ) from None

    role_changed = (
        request_data.role_id is not None
        and request_data.role_id != existing_user_account.role.role_id
    )

    try:
        updated_user_account = (
            await services.user_accounts_service.update_user_account_by_user_account_id(
                user_account_id=str(user_account_id),
                username=request_data.username,
                password=request_data.password,
                role_id=request_data.role_id,
            )
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountUsernameAlreadyExistsError as exc:
        raise api_excs.UserAccountUsernameAlreadyExistsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidUserAccountUsernameError as exc:
        raise api_excs.InvalidUserAccountUsernameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.EmptyUserAccountPasswordError as exc:
        raise api_excs.EmptyUserAccountPasswordError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountPasswordTooLongError as exc:
        raise api_excs.UserAccountPasswordTooLongError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidUserAccountRoleError as exc:
        raise api_excs.InvalidUserAccountRoleError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.UserAccountNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=str(user_account_id),
        ) from None

    # The service writes a new hash, with a new salt, exactly when the password changed,
    # so the stored hashes differ exactly then.
    password_changed = (
        updated_user_account.password_hash != existing_user_account.password_hash
    )

    if role_changed:
        services.users_service.delete_users_by_user_account_id(
            user_account_id=updated_user_account.user_account_id,
        )
    elif password_changed:
        _revoke_other_account_sessions(
            users_service=services.users_service,
            user_account_id=updated_user_account.user_account_id,
            excluded_user_id=user.user_id,
        )

    return user_account_to_model(user_account=updated_user_account)


@router.delete(
    "/{user_account_id}",
    dependencies=[requires(UserPermissions.DELETE_USER_ACCOUNT)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _user_account_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete User Account",
    description="Delete the specified user account.",
)
async def delete_user_account(
    user_account_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.user_accounts_service.delete_user_account_by_user_account_id(
            user_account_id=str(user_account_id),
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=str(user_account_id),
        ) from None


@router.post(
    "/{user_account_id}/logout",
    dependencies=[requires(UserPermissions.LOGOUT_USER_ACCOUNT)],
    responses={
        204: {},
        404: {"model": _user_account_not_found_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    status_code=204,
    summary="Log Out User Account",
    description="End all sessions associated with the specified user account.",
)
async def logout_user_account(
    user_account_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.user_accounts_service.get_user_account_by_user_account_id(
            user_account_id=str(user_account_id)
        )
    except svc_excs.UserAccountsDatabaseError:
        raise InternalServerError() from None
    except svc_excs.UserAccountIDNotFoundError:
        raise api_excs.UserAccountNotFoundError(
            user_account_id=str(user_account_id)
        ) from None

    services.users_service.delete_users_by_user_account_id(
        user_account_id=user_account_id,
    )
