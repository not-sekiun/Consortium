from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.request_body_models import CreateRoleRequestBodyModel
from consortium.api.models.request_data_models import (
    UpdateRoleRequestDataModel,
)
from consortium.api.models.role_models import RoleModel, RoleSort
from consortium.framework.service_exceptions import (
    authorization_service_exceptions as svc_excs,
)
from consortium.server.api.mappers import role_to_model
from consortium.server.exceptions.api_exceptions import roles_api_exceptions as api_excs
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.api_exceptions.pydantic_validation_api_exceptions import (
    InvalidUUIDError,
)
from consortium.server.models.union_response_models import (
    RequestValidationErrorResponse,
    RoleCreationValidationErrorResponse,
    RoleUpdateValidationErrorResponse,
)
from consortium.server.server_dependencies import CollectionQuery, Services, requires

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
_role_name_already_exists_error = (
    api_excs.RoleNameAlreadyExistsError.from_consortium_exception(
        consortium_exception=svc_excs.RoleNameAlreadyExistsError(name="<name>"),
    )
)
_role_in_use_error = api_excs.RoleInUseError.from_consortium_exception(
    consortium_exception=svc_excs.RoleInUseError(role_id="<role_id>"),
)
_invalid_uuid_error = InvalidUUIDError(resource_name="role", uuid_value="<uuid_value>")


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_ROLE)],
    status_code=201,
    responses={
        201: {"model": RoleModel},
        409: {"model": _role_name_already_exists_error.to_pydantic_model()},
        422: {"model": RoleCreationValidationErrorResponse},
    },
    summary="Create Role",
    description="Create a role that grants the supplied permissions.",
)
async def create_role(
    create_role_request_body: CreateRoleRequestBodyModel,
    services: Services,
) -> RoleModel:
    try:
        role = await services.authorization.create_role(
            name=create_role_request_body.name,
            description=create_role_request_body.description,
            permissions=create_role_request_body.permissions,
        )
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    except svc_excs.EmptyRoleNameError as exc:
        raise api_excs.EmptyRoleNameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RoleNameAlreadyExistsError as exc:
        raise api_excs.RoleNameAlreadyExistsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    return role_to_model(role=role)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_ROLES)],
    responses={
        200: {"model": list[RoleModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Roles",
    description=(
        "List roles and the permissions they grant. They can be filtered, searched "
        "by name and description, sorted and paged."
    ),
)
async def get_all_roles(
    services: Services,
    collection_query: CollectionQuery,
    sort: RoleSort = "name",
) -> list[RoleModel]:
    try:
        roles = await services.authorization.get_all_roles(
            ids=collection_query.ids,
            id_prefix=collection_query.id_prefix,
            search=collection_query.search,
            sort=sort,
            limit=collection_query.limit,
            offset=collection_query.offset,
        )
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    return [role_to_model(role=role) for role in roles]


@router.get(
    "/{role_id}",
    dependencies=[requires(UserPermissions.READ_ROLE)],
    responses={
        200: {"model": RoleModel},
        404: {"model": _role_not_found_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    summary="Get Role By ID",
    description="Return the specified role.",
)
async def get_role(role_id: UUID4, services: Services) -> RoleModel:
    try:
        role = await services.authorization.get_role(role_id=role_id)
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    except svc_excs.RoleIDNotFoundError:
        raise api_excs.RoleNotFoundError(role_id=str(role_id)) from None
    return role_to_model(role=role)


@router.patch(
    "/{role_id}",
    dependencies=[requires(UserPermissions.UPDATE_ROLE)],
    responses={
        200: {"model": RoleModel},
        404: {"model": _role_not_found_error.to_pydantic_model()},
        409: {"model": _role_name_already_exists_error.to_pydantic_model()},
        422: {"model": RoleUpdateValidationErrorResponse},
    },
    summary="Update Role",
    description=(
        "Update a role's name, description or permissions. Permission changes apply "
        "to every session holding the role from its next request."
    ),
)
async def update_role(
    role_id: UUID4,
    request_data: UpdateRoleRequestDataModel,
    services: Services,
) -> RoleModel:
    try:
        role = await services.authorization.update_role(
            role_id=role_id,
            name=request_data.name,
            description=request_data.description,
            permissions=request_data.permissions,
        )
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    except svc_excs.RoleIDNotFoundError:
        raise api_excs.RoleNotFoundError(role_id=str(role_id)) from None
    except svc_excs.EmptyRoleNameError as exc:
        raise api_excs.EmptyRoleNameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.RoleNameAlreadyExistsError as exc:
        raise api_excs.RoleNameAlreadyExistsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    return role_to_model(role=role)


@router.delete(
    "/{role_id}",
    dependencies=[requires(UserPermissions.DELETE_ROLE)],
    status_code=204,
    responses={
        204: {},
        404: {"model": _role_not_found_error.to_pydantic_model()},
        409: {"model": _role_in_use_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Role",
    description="Delete a role. A role that user accounts hold cannot be deleted.",
)
async def delete_role(role_id: UUID4, services: Services) -> None:
    try:
        await services.authorization.delete_role(role_id=role_id)
    except svc_excs.RolesDatabaseError:
        raise InternalServerError() from None
    except svc_excs.RoleIDNotFoundError:
        raise api_excs.RoleNotFoundError(role_id=str(role_id)) from None
    except svc_excs.RoleInUseError as exc:
        raise api_excs.RoleInUseError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
