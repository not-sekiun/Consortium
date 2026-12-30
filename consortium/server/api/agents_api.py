from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.agent_models import (
    AgentModel,
    AgentSort,
)
from consortium.api.models.enums import AgentStatus, UserPermissions
from consortium.api.models.request_body_models import (
    AgentTaskRequestBodyModel,
    UpdateAgentRequestBodyModel,
)
from consortium.api.models.task_models import TaskModel
from consortium.framework.object_exceptions import (
    agent_object_exceptions as obj_excs,
)
from consortium.framework.service_exceptions import (
    agents_service_exceptions as svc_excs,
    tasks_service_exceptions as tasks_svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    agents_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.union_response_models import (
    AgentTaskingValidationErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import (
    CollectionQuery,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/agents",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Agents"],
)

_agent_not_found_error = api_excs.AgentNotFoundError.from_consortium_exception(
    consortium_exception=svc_excs.AgentNotFoundError(agent_id="string"),
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_AGENTS)],
    responses={
        200: {"model": list[AgentModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Agents",
    description=(
        "List registered agents. They can be filtered, searched by name, description, "
        "hostname, user, remote IP and local IP, sorted and paged."
    ),
)
async def get_all_agents(
    services: Services,
    collection_query: CollectionQuery,
    agent_type: str | None = None,
    status: AgentStatus | None = None,
    listener_id: UUID4 | None = None,
    sort: AgentSort = "datetime_first_checked_in",
):
    agents = services.agents.get_all(
        agent_type=agent_type,
        status=status,
        listener_id=listener_id,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [AgentModel(**agent.to_json()) for agent in agents]


@router.get(
    "/{agent_id}",
    dependencies=[requires(UserPermissions.READ_AGENT)],
    responses={
        200: {"model": AgentModel},
        404: {"model": _agent_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Agent By ID",
    description="Return the specified agent.",
)
async def get_agent(
    agent_id: UUID4,
    services: Services,
):
    try:
        return AgentModel(**services.agents.get(agent_id).to_json())
    except svc_excs.AgentNotFoundError as exc:
        raise api_excs.AgentNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None


@router.post(
    "/{agent_id}/tasks",
    dependencies=[requires(UserPermissions.TASK_AGENT)],
    status_code=201,
    responses={
        201: {"model": TaskModel},
        404: {"model": _agent_not_found_error.to_pydantic_model()},
        422: {"model": AgentTaskingValidationErrorResponse},
    },
    summary="Task Agent",
    description="Queue a command with the supplied arguments for the specified agent.",
)
async def task_agent(
    agent_id: UUID4,
    agent_task_request_body: AgentTaskRequestBodyModel,
    services: Services,
) -> TaskModel:
    command = agent_task_request_body.command
    arguments = agent_task_request_body.arguments

    try:
        task = await services.agents.task(
            agent_id=agent_id, command=command, arguments=arguments
        )
    except svc_excs.AgentNotFoundError as exc:
        raise api_excs.AgentNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.AgentCapabilityNotFoundError as exc:
        raise api_excs.AgentCapabilityNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.AgentCapabilityNotSupportedError as exc:
        raise api_excs.AgentCapabilityNotSupportedError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.AgentCapabilityOptionNotFoundError as exc:
        raise api_excs.AgentCapabilityOptionNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.AgentCapabilityOptionValueValidationError as exc:
        raise api_excs.AgentCapabilityOptionValueValidationError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.MissingRequiredAgentCapabilityOptionError as exc:
        raise api_excs.MissingRequiredAgentCapabilityOptionError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except obj_excs.AgentCapabilityValidatingFunctionError as exc:
        raise api_excs.AgentCapabilityValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except tasks_svc_excs.TasksDatabaseError:
        raise InternalServerError() from None

    return TaskModel.model_validate(task.to_json())


@router.patch(
    "/{agent_id}",
    dependencies=[requires(UserPermissions.UPDATE_AGENT)],
    responses={
        200: {"model": AgentModel},
        404: {"model": _agent_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Update Agent",
    description="Update the name or description of the specified agent.",
)
async def update_agent(
    agent_id: UUID4,
    services: Services,
    update_agent_request_body: UpdateAgentRequestBodyModel,
) -> AgentModel:
    name = update_agent_request_body.name
    description = update_agent_request_body.description

    try:
        agent = services.agents.update(
            agent_id=agent_id, name=name, description=description
        )
    except svc_excs.AgentNotFoundError as exc:
        raise api_excs.AgentNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None

    return AgentModel(**agent.to_json())


@router.delete(
    "/{agent_id}",
    dependencies=[requires(UserPermissions.DELETE_AGENT)],
    status_code=204,
    responses={
        204: {},
        404: {"model": _agent_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Agent",
    description="Delete the specified agent from the server.",
)
async def delete_agent(
    agent_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.agents.delete(agent_id=agent_id)
    except svc_excs.AgentNotFoundError as exc:
        raise api_excs.AgentNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
