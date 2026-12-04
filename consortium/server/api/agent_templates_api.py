from fastapi import APIRouter
from pydantic import UUID4

from consortium.framework._core.framework_exceptions import (
    agent_templates_framework_exceptions,
)
from consortium.server.exceptions.api_exceptions import (
    agent_templates_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.exceptions.service_exceptions import (
    agent_templates_service_exceptions as svc_excs,
)
from consortium.server.models.agent_generator_models import AgentGeneratorModel
from consortium.server.models.agent_template_models import AgentTemplateModel
from consortium.server.models.request_body_models import (
    CreateAgentGeneratorRequestBodyModel,
)
from consortium.server.models.union_response_models import (
    AgentTemplateOptionsValidationErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.objects.user_account_objects import UserPermissions
from consortium.server.server_dependencies import (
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
            agent_template_id="<agent_template_id>"
        )
    )
)


@router.post(
    "/{agent_template_id}",
    dependencies=[requires(UserPermissions.CREATE_AGENT_GENERATOR)],
    status_code=201,
    responses={
        201: {"model": AgentGeneratorModel},
        404: {"model": _agent_template_not_found_error.to_pydantic_model()},
        422: {"model": AgentTemplateOptionsValidationErrorResponse},
    },
    summary="Create Agent Generator From Template",
    description="Create an agent generator from the specified template and supplied options.",
)
async def create_agent_generator_through_agent_template_by_agent_template_id(
    agent_template_id: UUID4,
    create_agent_generator_request_body: CreateAgentGeneratorRequestBodyModel,
    services: Services,
) -> AgentGeneratorModel:
    try:
        agent_generator = services.agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
            agent_template_id=agent_template_id,
            parameters=create_agent_generator_request_body.options,
            name=create_agent_generator_request_body.name,
            description=create_agent_generator_request_body.description,
        )
    except svc_excs.AgentTemplateNotFoundError as exc:
        raise api_excs.AgentTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_templates_framework_exceptions.AgentTemplateOptionNotFoundError as exc:
        raise api_excs.AgentTemplateOptionNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.AgentTemplateOptionValueValidationError
    ) as exc:
        raise api_excs.AgentTemplateOptionValueValidationError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.MissingRequiredAgentTemplateOptionError
    ) as exc:
        raise api_excs.MissingRequiredAgentTemplateOptionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.AgentTemplateValidatingFunctionError
    ) as exc:
        raise api_excs.AgentTemplateValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AgentGeneratorModel(**agent_generator.to_json())


@router.get(
    "/all",
    dependencies=[requires(UserPermissions.READ_ALL_AGENT_TEMPLATES)],
    responses={
        200: {"model": list[AgentTemplateModel]},
    },
    summary="Get All Agent Templates",
    description="List all registered agent templates and their options.",
)
async def get_all_agent_templates(
    services: Services,
) -> list[AgentTemplateModel]:
    return [
        AgentTemplateModel(**agent_template.to_json())
        for agent_template in services.agent_templates_service.get_all_agent_templates()
    ]


@router.get(
    "/{agent_template_id}",
    dependencies=[requires(UserPermissions.READ_AGENT_TEMPLATE_BY_AGENT_TEMPLATE_ID)],
    responses={
        200: {"model": AgentTemplateModel},
        404: {"model": _agent_template_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Agent Template By ID",
    description="Return the specified agent template and its options.",
)
async def get_agent_template_by_agent_template_id(
    agent_template_id: UUID4,
    services: Services,
) -> AgentTemplateModel:
    try:
        agent_template = (
            services.agent_templates_service.get_agent_template_by_agent_template_id(
                agent_template_id,
            )
        )
    except svc_excs.AgentTemplateNotFoundError as exc:
        raise api_excs.AgentTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AgentTemplateModel(**agent_template.to_json())
