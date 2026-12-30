from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import UUID4

from consortium.api.models.credential_models import (
    CredentialBulkIngestResultModel,
    CredentialIngestResultModel,
    CredentialModel,
    CredentialSecretModel,
    CredentialSightingModel,
    CredentialSort,
)
from consortium.api.models.enums import (
    CredentialStatus,
    CredentialType,
    UserPermissions,
)
from consortium.api.models.request_body_models import (
    CreateCredentialRequestBodyModel,
    CreateCredentialsRequestBodyModel,
)
from consortium.api.models.request_data_models import (
    UpdateCredentialRequestDataModel,
)
from consortium.framework.objects.credential_objects import CredentialInput
from consortium.framework.service_exceptions import (
    agents_service_exceptions as agent_svc_excs,
    credentials_service_exceptions as svc_excs,
)
from consortium.server.api.mappers import (
    credential_secret_to_model,
    credential_sighting_to_model,
    credential_to_model,
)
from consortium.server.exceptions.api_exceptions import (
    credentials_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.base_api_exception import (
    BaseAPIError,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.union_response_models import (
    CredentialIngestValidationErrorResponse,
    CredentialListValidationErrorResponse,
    CredentialUpdateValidationErrorResponse,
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
    prefix="/api/credentials",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Credentials"],
)

_credential_not_found_error = api_excs.CredentialNotFoundError(
    credential_id="<credential_id>",
)


def _map_validation_error(
    exc: svc_excs.EmptyCredentialSecretError | svc_excs.InvalidCredentialFieldError,
) -> BaseAPIError:
    if isinstance(exc, svc_excs.EmptyCredentialSecretError):
        return api_excs.EmptyCredentialSecretError.from_consortium_exception(
            consortium_exception=exc,
        )
    return api_excs.InvalidCredentialFieldError.from_consortium_exception(
        consortium_exception=exc,
    )


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_CREDENTIALS)],
    responses={
        200: {"model": list[CredentialModel]},
        422: {"model": CredentialListValidationErrorResponse},
    },
    summary="Get All Credentials",
    description=(
        "List harvested credentials, without their secrets. They can be filtered, "
        "searched by realm, username and description, sorted and paged. Filtering by "
        "`secret_hash` also requires the `REVEAL_CREDENTIAL_SECRET` permission."
    ),
)
async def get_all_credentials(
    services: Services,
    user: Annotated[User, Depends(get_current_user)],
    collection_query: CollectionQuery,
    realm: str | None = None,
    username: str | None = None,
    secret_type: CredentialType | None = None,
    status: CredentialStatus | None = None,
    tag: str | None = None,
    secret_hash: str | None = None,
    agent_id: UUID4 | None = None,
    artifact_id: UUID | None = None,
    sort: CredentialSort = "datetime_first_seen",
) -> list[CredentialModel]:
    # The filter tells whether a guess at a secret is right.
    if secret_hash is not None and not services.authorization.has_permission(
        role_id=user.role.role_id,
        permission=UserPermissions.REVEAL_CREDENTIAL_SECRET,
    ):
        raise ForbiddenError
    try:
        credentials = await services.credentials.get_all(
            realm=realm,
            username=username,
            secret_type=secret_type,
            status=status,
            tag=tag,
            secret_hash=secret_hash,
            agent_id=agent_id,
            artifact_id=artifact_id,
            ids=collection_query.ids,
            id_prefix=collection_query.id_prefix,
            search=collection_query.search,
            sort=sort,
            limit=collection_query.limit,
            offset=collection_query.offset,
        )
    except svc_excs.InvalidCredentialFieldError as exc:
        raise _map_validation_error(exc=exc) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return [credential_to_model(credential=credential) for credential in credentials]


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_CREDENTIAL)],
    responses={
        200: {"model": CredentialIngestResultModel},
        422: {"model": CredentialIngestValidationErrorResponse},
    },
    summary="Ingest Credential",
    description=(
        "Ingest a single harvested credential. A credential whose identity already "
        "exists is merged into it rather than duplicated; `created` says which happened."
    ),
)
async def create_credential(
    request_body: CreateCredentialRequestBodyModel,
    services: Services,
) -> CredentialIngestResultModel:
    try:
        result = await services.credentials.create(
            secret=request_body.secret,
            secret_type=request_body.secret_type,
            username=request_body.username,
            realm=request_body.realm,
            status=request_body.status,
            description=request_body.description,
            tags=request_body.tags,
            credential_data=request_body.credential_data,
            agent_id=request_body.agent_id,
            task_id=request_body.task_id,
            artifact_id=request_body.artifact_id,
            host=request_body.host,
            origin=request_body.origin,
        )
    except (
        svc_excs.EmptyCredentialSecretError,
        svc_excs.InvalidCredentialFieldError,
    ) as exc:
        raise _map_validation_error(exc=exc) from None
    except agent_svc_excs.AgentNotFoundError as exc:
        raise api_excs.UnknownCredentialAgentError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return CredentialIngestResultModel(
        credential=credential_to_model(credential=result.credential),
        created=result.created,
    )


@router.post(
    "/batch",
    dependencies=[requires(UserPermissions.CREATE_CREDENTIAL)],
    responses={
        200: {"model": CredentialBulkIngestResultModel},
        422: {"model": CredentialIngestValidationErrorResponse},
    },
    summary="Ingest Credentials In Bulk",
    description=(
        "Ingest a batch of harvested credentials in one transaction. The whole batch "
        "fails if any item is invalid."
    ),
)
async def create_credentials(
    request_body: CreateCredentialsRequestBodyModel,
    services: Services,
) -> CredentialBulkIngestResultModel:
    items = [
        CredentialInput(
            secret=item.secret,
            secret_type=item.secret_type,
            username=item.username,
            realm=item.realm,
            status=item.status,
            description=item.description,
            tags=item.tags,
            credential_data=item.credential_data,
            agent_id=item.agent_id,
            task_id=item.task_id,
            artifact_id=item.artifact_id,
            host=item.host,
            origin=item.origin,
        )
        for item in request_body.items
    ]
    try:
        result = await services.credentials.create_many(items=items)
    except (
        svc_excs.EmptyCredentialSecretError,
        svc_excs.InvalidCredentialFieldError,
    ) as exc:
        raise _map_validation_error(exc=exc) from None
    except agent_svc_excs.AgentNotFoundError as exc:
        raise api_excs.UnknownCredentialAgentError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return CredentialBulkIngestResultModel(
        created_count=result.created_count,
        merged_count=result.merged_count,
        credentials=[
            credential_to_model(credential=credential)
            for credential in result.credentials
        ],
    )


@router.get(
    "/{credential_id}",
    dependencies=[requires(UserPermissions.READ_CREDENTIAL)],
    responses={
        200: {"model": CredentialModel},
        404: {"model": _credential_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Credential By ID",
    description="Return the specified credential's metadata.",
)
async def get_credential(
    credential_id: UUID4,
    services: Services,
) -> CredentialModel:
    try:
        credential = await services.credentials.get(
            credential_id=str(credential_id),
        )
    except svc_excs.CredentialNotFoundError:
        raise api_excs.CredentialNotFoundError(
            credential_id=str(credential_id),
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return credential_to_model(credential=credential)


@router.get(
    "/{credential_id}/secret",
    dependencies=[requires(UserPermissions.REVEAL_CREDENTIAL_SECRET)],
    responses={
        200: {"model": CredentialSecretModel},
        404: {"model": _credential_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Credential Secret",
    description="Return the specified credential's plaintext secret.",
)
async def get_credential_secret(
    credential_id: UUID4,
    services: Services,
) -> CredentialSecretModel:
    try:
        secret = await services.credentials.get_secret(
            credential_id=str(credential_id),
        )
    except svc_excs.CredentialNotFoundError:
        raise api_excs.CredentialNotFoundError(
            credential_id=str(credential_id),
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return credential_secret_to_model(secret=secret)


@router.get(
    "/{credential_id}/sightings",
    dependencies=[requires(UserPermissions.READ_CREDENTIAL)],
    responses={
        200: {"model": list[CredentialSightingModel]},
        404: {"model": _credential_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Credential Sightings",
    description="List every recorded sighting of the specified credential, oldest first.",
)
async def get_credential_sightings(
    credential_id: UUID4,
    services: Services,
) -> list[CredentialSightingModel]:
    try:
        sightings = await services.credentials.get_sightings(
            credential_id=str(credential_id),
        )
    except svc_excs.CredentialNotFoundError:
        raise api_excs.CredentialNotFoundError(
            credential_id=str(credential_id),
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return [credential_sighting_to_model(sighting=sighting) for sighting in sightings]


@router.patch(
    "/{credential_id}",
    dependencies=[requires(UserPermissions.UPDATE_CREDENTIAL)],
    responses={
        200: {"model": CredentialModel},
        404: {"model": _credential_not_found_error.to_pydantic_model()},
        422: {"model": CredentialUpdateValidationErrorResponse},
    },
    summary="Update Credential",
    description="Update a credential's status, description, tags or structured data.",
)
async def update_credential(
    credential_id: UUID4,
    request_data: UpdateCredentialRequestDataModel,
    services: Services,
) -> CredentialModel:
    try:
        credential = await services.credentials.update(
            credential_id=str(credential_id),
            status=request_data.status,
            description=request_data.description,
            tags=request_data.tags,
            credential_data=request_data.credential_data,
        )
    except svc_excs.InvalidCredentialFieldError as exc:
        raise _map_validation_error(exc=exc) from None
    except svc_excs.CredentialNotFoundError:
        raise api_excs.CredentialNotFoundError(
            credential_id=str(credential_id),
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
    return credential_to_model(credential=credential)


@router.delete(
    "/{credential_id}",
    dependencies=[requires(UserPermissions.DELETE_CREDENTIAL)],
    status_code=204,
    responses={
        204: {},
        404: {"model": _credential_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Credential",
    description="Delete the specified credential and all of its sightings.",
)
async def delete_credential(
    credential_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.credentials.delete(credential_id=str(credential_id))
    except svc_excs.CredentialNotFoundError:
        raise api_excs.CredentialNotFoundError(
            credential_id=str(credential_id),
        ) from None
    except svc_excs.CredentialsDatabaseError:
        raise InternalServerError() from None
