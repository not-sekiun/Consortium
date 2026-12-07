from fastapi import APIRouter
from pydantic import UUID4

from consortium.server.exceptions.api_exceptions import roles_api_exceptions as api_excs
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.api_exceptions.pydantic_validation_api_exceptions import (
    InvalidUUIDError,
)
from consortium.server.exceptions.service_exceptions import (
    authorization_service_exceptions as svc_excs,
)
from consortium.server.models.role_models import RoleModel
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server_dependencies import Services, requires

router = APIRouter(
    prefix="/api/roles",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Roles"],
)

_role_not_found_error = api_excs.RoleNotFoundError(role_id="<role_id>")
_invalid_uuid_error = InvalidUUIDError(resource_name="role", uuid_value="<uuid_value>")


@router.get(
    "/all",
    dependencies=[requires(UserPermissions.READ_ALL_ROLES)],
    responses={200: {"model": list[RoleModel]}},
    summary="Get All Roles",
    description="List every role and the permissions it grants.",
)
async def get_all_roles(services: Services) -> list[RoleModel]:
    try:
        return await services.authorization_service.get_all_roles()
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None


@router.get(
    "/{role_id}",
    dependencies=[requires(UserPermissions.READ_ROLE_BY_ROLE_ID)],
    responses={
        200: {"model": RoleModel},
        404: {"model": _role_not_found_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    summary="Get Role By ID",
    description="Return the specified role.",
)
async def get_role_by_role_id(role_id: UUID4, services: Services) -> RoleModel:
    try:
        return await services.authorization_service.get_role_by_role_id(role_id=role_id)
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    except svc_excs.RoleIDNotFoundError:
        raise api_excs.RoleNotFoundError(role_id=str(role_id)) from None
