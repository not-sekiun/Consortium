from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import UserPermissions
from consortium.api.models.listener_template_models import (
    ListenerTemplateModel,
    ListenerTemplateSort,
)
from consortium.framework.service_exceptions import (
    listener_templates_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    listener_templates_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.union_response_models import (
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import (
    CollectionQuery,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/listener-templates",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Listener Templates"],
)

_listener_template_not_found_error = (
    api_excs.ListenerTemplateNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.ListenerTemplateIDNotFoundError(
            extension_id="<listener_template_id>"
        )
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_LISTENER_TEMPLATES)],
    responses={
        200: {"model": list[ListenerTemplateModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Listener Templates",
    description=(
        "List registered listener templates and their options. They can be "
        "filtered, searched by label, name and description, sorted and paged."
    ),
)
async def get_all_listener_templates(
    services: Services,
    collection_query: CollectionQuery,
    listener_type: str | None = None,
    sort: ListenerTemplateSort = "label",
) -> list[ListenerTemplateModel]:
    listener_templates = services.listener_templates.get_all(
        listener_type=listener_type,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [
        ListenerTemplateModel(**listener_template.to_json())
        for listener_template in listener_templates
    ]


@router.get(
    "/{listener_template_id}",
    dependencies=[requires(UserPermissions.READ_LISTENER_TEMPLATE)],
    responses={
        200: {"model": ListenerTemplateModel},
        404: {"model": _listener_template_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Listener Template By ID",
    description="Return the specified listener template and its options.",
)
async def get_listener_template(
    listener_template_id: UUID4,
    services: Services,
):
    try:
        listener_template = services.listener_templates.get(
            listener_template_id=listener_template_id,
        )
    except svc_excs.ListenerTemplateNotFoundError as exc:
        raise api_excs.ListenerTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return ListenerTemplateModel(**listener_template.to_json())
