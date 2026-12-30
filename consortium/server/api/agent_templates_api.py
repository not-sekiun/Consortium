from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.agent_template_models import (
    AgentTemplateModel,
    AgentTemplateSort,
)
from consortium.api.models.enums import UserPermissions
from consortium.framework.service_exceptions import (
    agent_templates_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    agent_templates_api_exceptions as api_excs,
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
    prefix="/api/agent-templates",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Agent Templates"],
)

_agent_template_not_found_error = (
    api_excs.AgentTemplateNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.AgentTemplateIDNotFoundError(
            extension_id="<agent_template_id>"
        )
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_AGENT_TEMPLATES)],
    responses={
        200: {"model": list[AgentTemplateModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Agent Templates",
    description=(
        "List registered agent templates and their options. They can be filtered, "
        "searched by label, name and description, sorted and paged."
    ),
)
async def get_all_agent_templates(
    services: Services,
    collection_query: CollectionQuery,
    agent_type: str | None = None,
    sort: AgentTemplateSort = "label",
) -> list[AgentTemplateModel]:
    agent_templates = services.agent_templates.get_all(
        agent_type=agent_type,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [
        AgentTemplateModel(**agent_template.to_json())
        for agent_template in agent_templates
    ]


@router.get(
    "/{agent_template_id}",
    dependencies=[requires(UserPermissions.READ_AGENT_TEMPLATE)],
    responses={
        200: {"model": AgentTemplateModel},
        404: {"model": _agent_template_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Agent Template By ID",
    description="Return the specified agent template and its options.",
)
async def get_agent_template(
    agent_template_id: UUID4,
    services: Services,
) -> AgentTemplateModel:
    try:
        agent_template = services.agent_templates.get(
            agent_template_id,
        )
    except svc_excs.AgentTemplateNotFoundError as exc:
        raise api_excs.AgentTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AgentTemplateModel(**agent_template.to_json())
