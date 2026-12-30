from typing import Any

from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.request_body_models import (
    CreateStageRequestBodyModel,
    UpdateStageRequestBodyModel,
)
from consortium.api.models.stage_models import StageModel, StageSort
from consortium.framework.service_exceptions import (
    listeners_service_exceptions,
    repository_service_exceptions,
    staging_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    listeners_api_exceptions,
    repository_api_exceptions,
    stages_api_exceptions as api_excs,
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
    RequestValidationErrorResponse,
    StageCreationNotFoundErrorResponse,
    StageCreationValidationErrorResponse,
    StageUpdateNotFoundErrorResponse,
    StageUpdateValidationErrorResponse,
)
from consortium.server.server_dependencies import (
    CollectionQuery,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/stages",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Stages"],
)

_stage_not_found_error = api_excs.StageNotFoundError.from_consortium_exception(
    consortium_exception=svc_excs.StageNotFoundError(identifier="<stage_id>"),
)
_duplicate_stage_key_error = api_excs.DuplicateStageKeyError.from_consortium_exception(
    consortium_exception=svc_excs.DuplicateStageKeyError(key="<key>"),
)
_invalid_uuid_error = InvalidUUIDError(resource_name="stage", uuid_value="<uuid_value>")


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_STAGE)],
    status_code=201,
    responses={
        201: {"model": StageModel},
        404: {"model": StageCreationNotFoundErrorResponse},
        409: {"model": _duplicate_stage_key_error.to_pydantic_model()},
        422: {"model": StageCreationValidationErrorResponse},
    },
    summary="Create Stage",
    description="Create a hosted stage backed by a payload or asset.",
)
async def create_stage(
    create_stage_request_body: CreateStageRequestBodyModel,
    services: Services,
) -> StageModel:
    try:
        stage = await services.staging.create(
            source_type=create_stage_request_body.source_type,
            resource_id=create_stage_request_body.resource_id,
            key=create_stage_request_body.key,
            name=create_stage_request_body.name,
            description=create_stage_request_body.description,
            allowed_listener_ids=create_stage_request_body.allowed_listener_ids,
            max_downloads=create_stage_request_body.max_downloads,
            enabled=create_stage_request_body.enabled,
            stage_data=create_stage_request_body.stage_data,
        )
    except repository_service_exceptions.ResourceNotFoundError as exc:
        raise repository_api_exceptions.RepositoryResourceNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_service_exceptions.ListenerNotFoundError as exc:
        raise listeners_api_exceptions.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.DuplicateStageKeyError as exc:
        raise api_excs.DuplicateStageKeyError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageKeyError as exc:
        raise api_excs.InvalidStageKeyError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageMaxDownloadsError as exc:
        raise api_excs.InvalidStageMaxDownloadsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageAllowedListenersError as exc:
        raise api_excs.InvalidStageAllowedListenersError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.StagingDatabaseError:
        raise InternalServerError() from None

    return StageModel.model_validate(stage.to_json())


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_STAGES)],
    responses={
        200: {"model": list[StageModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Stages",
    description=(
        "List hosted stages. They can be filtered, searched by name, description and "
        "key, sorted and paged."
    ),
)
async def get_all_stages(
    services: Services,
    collection_query: CollectionQuery,
    resource_id: UUID4 | None = None,
    enabled: bool | None = None,
    sort: StageSort = "datetime_created",
) -> list[StageModel]:
    try:
        stages = await services.staging.get_all(
            resource_id=resource_id,
            enabled=enabled,
            ids=collection_query.ids,
            id_prefix=collection_query.id_prefix,
            search=collection_query.search,
            sort=sort,
            limit=collection_query.limit,
            offset=collection_query.offset,
        )
    except svc_excs.StagingDatabaseError:
        raise InternalServerError() from None
    return [StageModel.model_validate(stage.to_json()) for stage in stages]


@router.get(
    "/{stage_id}",
    dependencies=[requires(UserPermissions.READ_STAGE)],
    responses={
        200: {"model": StageModel},
        404: {"model": _stage_not_found_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    summary="Get Stage By ID",
    description="Return the specified hosted stage.",
)
async def get_stage(
    stage_id: UUID4,
    services: Services,
) -> StageModel:
    try:
        stage = await services.staging.get(stage_id=stage_id)
    except svc_excs.StageNotFoundError as exc:
        raise api_excs.StageNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.StagingDatabaseError:
        raise InternalServerError() from None

    return StageModel.model_validate(stage.to_json())


@router.patch(
    "/{stage_id}",
    dependencies=[requires(UserPermissions.UPDATE_STAGE)],
    responses={
        200: {"model": StageModel},
        404: {"model": StageUpdateNotFoundErrorResponse},
        409: {"model": _duplicate_stage_key_error.to_pydantic_model()},
        422: {"model": StageUpdateValidationErrorResponse},
    },
    summary="Update Stage",
    description=(
        "Update a stage's configuration. Omitting `key`, `allowed_listener_ids`, or "
        "`max_downloads` leaves them unchanged; passing null clears them. Passing null "
        "for `name`, `description`, `enabled`, or `stage_data` leaves them unchanged."
    ),
)
async def update_stage(
    stage_id: UUID4,
    services: Services,
    update_stage_request_body: UpdateStageRequestBodyModel,
) -> StageModel:
    fields_set = update_stage_request_body.model_fields_set
    update_kwargs: dict[str, Any] = {
        "stage_id": stage_id,
        "name": update_stage_request_body.name,
        "description": update_stage_request_body.description,
    }
    if "key" in fields_set:
        update_kwargs["key"] = update_stage_request_body.key
    if "allowed_listener_ids" in fields_set:
        update_kwargs["allowed_listener_ids"] = (
            update_stage_request_body.allowed_listener_ids
        )
    if "max_downloads" in fields_set:
        update_kwargs["max_downloads"] = update_stage_request_body.max_downloads
    update_kwargs["enabled"] = update_stage_request_body.enabled
    update_kwargs["reset_download_count"] = (
        update_stage_request_body.reset_download_count
    )
    update_kwargs["stage_data"] = update_stage_request_body.stage_data

    try:
        stage = await services.staging.update(**update_kwargs)
    except svc_excs.StageNotFoundError as exc:
        raise api_excs.StageNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_service_exceptions.ListenerNotFoundError as exc:
        raise listeners_api_exceptions.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.DuplicateStageKeyError as exc:
        raise api_excs.DuplicateStageKeyError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageKeyError as exc:
        raise api_excs.InvalidStageKeyError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageMaxDownloadsError as exc:
        raise api_excs.InvalidStageMaxDownloadsError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidStageAllowedListenersError as exc:
        raise api_excs.InvalidStageAllowedListenersError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.StagingDatabaseError:
        raise InternalServerError() from None

    return StageModel.model_validate(stage.to_json())


@router.delete(
    "/{stage_id}",
    dependencies=[requires(UserPermissions.DELETE_STAGE)],
    status_code=204,
    responses={
        204: {},
        404: {"model": _stage_not_found_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    summary="Delete Stage",
    description="Delete the specified hosted stage.",
)
async def delete_stage(
    stage_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.staging.delete(stage_id=stage_id)
    except svc_excs.StageNotFoundError as exc:
        raise api_excs.StageNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.StagingDatabaseError:
        raise InternalServerError() from None
