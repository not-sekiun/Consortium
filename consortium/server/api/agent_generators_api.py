from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.agent_generator_models import AgentGeneratorModel
from consortium.api.models.enums import UserPermissions
from consortium.api.models.request_body_models import (
    CreateAgentGeneratorRequestBodyModel,
    UpdateAgentGeneratorRequestBodyModel,
)
from consortium.framework.framework_exceptions import (
    agent_generators_framework_exceptions,
    agent_templates_framework_exceptions,
)
from consortium.framework.service_exceptions import (
    agent_generators_service_exceptions as svc_excs,
    agent_templates_service_exceptions as templates_svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    agent_generators_api_exceptions as api_excs,
    agent_templates_api_exceptions as templates_api_excs,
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
    AgentGeneratorStartConflictErrorResponse,
    AgentGeneratorStopConflictErrorResponse,
    AgentGeneratorUpdateValidationErrorResponse,
    AgentTemplateOptionsValidationErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import (
    EventLogPagination,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/agent-generators",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Agent Generators"],
)

_agent_generator_not_found_error = (
    api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
        consortium_exception=svc_excs.AgentGeneratorNotFoundError(
            agent_generator_id="<agent_generator_id>"
        )
    )
)
_agent_generator_already_running_error = api_excs.AgentGeneratorAlreadyRunningError.from_consortium_exception(
    consortium_exception=agent_generators_framework_exceptions.AgentGeneratorAlreadyRunningError(
        runnable_str="<agent_generator_str>"
    )
)
_invalid_uuid_error = InvalidUUIDError(
    resource_name="agent generator", uuid_value="<uuid_value>"
)
_agent_template_not_found_error = (
    templates_api_excs.AgentTemplateNotFoundError.from_consortium_exception(
        consortium_exception=templates_svc_excs.AgentTemplateIDNotFoundError(
            extension_id="<agent_template_id>"
        )
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_AGENT_GENERATORS)],
    responses={
        200: {"model": list[AgentGeneratorModel]},
    },
    summary="Get All Agent Generators",
    description="List all agent generators without event log entries.",
)
async def get_all_agent_generators(
    services: Services,
) -> list[AgentGeneratorModel]:
    # Collection responses omit per-resource event log entries so the total response
    # stays bounded regardless of how many generators exist. Use the detail endpoint to
    # page a specific generator's event log via limit/offset.
    return [
        AgentGeneratorModel(**agent_generator.to_json(include_event_log_entries=False))
        for agent_generator in services.agent_generators_service.get_all_agent_generators()
    ]


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_AGENT_GENERATOR)],
    status_code=201,
    responses={
        201: {"model": AgentGeneratorModel},
        404: {"model": _agent_template_not_found_error.to_pydantic_model()},
        422: {"model": AgentTemplateOptionsValidationErrorResponse},
    },
    summary="Create Agent Generator",
    description="Create an agent generator from the specified template and supplied options.",
)
async def create_agent_generator_through_agent_template_by_agent_template_id(
    create_agent_generator_request_body: CreateAgentGeneratorRequestBodyModel,
    services: Services,
) -> AgentGeneratorModel:
    try:
        agent_generator = services.agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
            agent_template_id=create_agent_generator_request_body.agent_template_id,
            parameters=create_agent_generator_request_body.options,
            name=create_agent_generator_request_body.name,
            description=create_agent_generator_request_body.description,
        )
    except templates_svc_excs.AgentTemplateNotFoundError as exc:
        raise templates_api_excs.AgentTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_templates_framework_exceptions.AgentTemplateOptionNotFoundError as exc:
        raise templates_api_excs.AgentTemplateOptionNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.AgentTemplateOptionValueValidationError
    ) as exc:
        raise templates_api_excs.AgentTemplateOptionValueValidationError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.MissingRequiredAgentTemplateOptionError
    ) as exc:
        raise templates_api_excs.MissingRequiredAgentTemplateOptionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.AgentTemplateValidatingFunctionError
    ) as exc:
        raise templates_api_excs.AgentTemplateValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AgentGeneratorModel(**agent_generator.to_json())


@router.get(
    "/{agent_generator_id}",
    dependencies=[requires(UserPermissions.READ_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)],
    responses={
        200: {"model": AgentGeneratorModel},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Agent Generator By ID",
    description="Return the specified agent generator with a page of its event log entries.",
)
async def get_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
    event_log_pagination: EventLogPagination,
) -> AgentGeneratorModel:
    try:
        return AgentGeneratorModel(
            **services.agent_generators_service.get_agent_generator_by_agent_generator_id(
                agent_generator_id,
            ).to_json(
                limit=event_log_pagination.limit,
                offset=event_log_pagination.offset,
            ),
        )
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None


@router.post(
    "/{agent_generator_id}/start",
    dependencies=[
        requires(UserPermissions.START_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)
    ],
    responses={
        202: {},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        409: {"model": AgentGeneratorStartConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    status_code=202,
    summary="Start Agent Generator",
    description="Request startup of the specified agent generator.",
)
async def start_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.agent_generators_service.start_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )
    except agent_generators_framework_exceptions.AgentGeneratorStartError as exc:
        raise api_excs.AgentGeneratorStartError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_generators_framework_exceptions.AgentGeneratorAlreadyRunningError
    ) as exc:
        raise api_excs.AgentGeneratorAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the generator's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None


@router.post(
    "/{agent_generator_id}/stop",
    dependencies=[requires(UserPermissions.STOP_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)],
    responses={
        202: {},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        409: {"model": AgentGeneratorStopConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    status_code=202,
    summary="Stop Agent Generator",
    description="Request a graceful stop of the specified agent generator.",
)
async def stop_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.agent_generators_service.stop_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorStopError as exc:
        raise api_excs.AgentGeneratorStopError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorNotRunningError as exc:
        raise api_excs.AgentGeneratorNotRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the generator's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None


@router.post(
    "/{agent_generator_id}/cancel",
    dependencies=[
        requires(UserPermissions.CANCEL_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)
    ],
    responses={
        202: {},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        409: {"model": AgentGeneratorStopConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    status_code=202,
    summary="Cancel Agent Generator",
    description="Cancel the specified running agent generator.",
)
async def cancel_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.agent_generators_service.cancel_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )
    except agent_generators_framework_exceptions.AgentGeneratorStopError as exc:
        raise api_excs.AgentGeneratorStopError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorNotRunningError as exc:
        raise api_excs.AgentGeneratorNotRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except agent_generators_framework_exceptions.AgentGeneratorFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the generator's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None


@router.patch(
    "/{agent_generator_id}",
    dependencies=[
        requires(UserPermissions.UPDATE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)
    ],
    responses={
        200: {"model": AgentGeneratorModel},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        409: {"model": _agent_generator_already_running_error.to_pydantic_model()},
        422: {"model": AgentGeneratorUpdateValidationErrorResponse},
    },
    summary="Update Agent Generator",
    description="Update the name, description, or parameters of a stopped agent generator.",
)
async def update_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
    update_agent_generator_request_body: UpdateAgentGeneratorRequestBodyModel,
) -> AgentGeneratorModel:
    name = update_agent_generator_request_body.name
    description = update_agent_generator_request_body.description
    parameters = update_agent_generator_request_body.parameters

    try:
        agent_generator = services.agent_generators_service.update_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
            name=name,
            description=description,
            parameters=parameters,
        )
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_generators_framework_exceptions.AgentGeneratorAlreadyRunningError
    ) as exc:
        raise api_excs.AgentGeneratorAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidAgentGeneratorParameterNameError as exc:
        raise api_excs.InvalidAgentGeneratorParameterNameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except svc_excs.InvalidAgentGeneratorParameterValueError as exc:
        raise api_excs.InvalidAgentGeneratorParameterValueError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_templates_framework_exceptions.AgentTemplateValidatingFunctionError
    ) as exc:
        raise templates_api_excs.AgentTemplateValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return AgentGeneratorModel(**agent_generator.to_json())


@router.delete(
    "/{agent_generator_id}",
    dependencies=[
        requires(UserPermissions.DELETE_AGENT_GENERATOR_BY_AGENT_GENERATOR_ID)
    ],
    status_code=204,
    responses={
        204: {},
        404: {"model": _agent_generator_not_found_error.to_pydantic_model()},
        409: {"model": _agent_generator_already_running_error.to_pydantic_model()},
        422: {"model": _invalid_uuid_error.to_pydantic_model()},
    },
    summary="Delete Agent Generator",
    description="Delete the specified stopped agent generator.",
)
async def delete_agent_generator_by_agent_generator_id(
    agent_generator_id: UUID4,
    services: Services,
) -> None:
    try:
        services.agent_generators_service.remove_agent_generator_by_agent_generator_id(
            agent_generator_id=agent_generator_id,
        )
    except svc_excs.AgentGeneratorNotFoundError as exc:
        raise api_excs.AgentGeneratorNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        agent_generators_framework_exceptions.AgentGeneratorAlreadyRunningError
    ) as exc:
        raise api_excs.AgentGeneratorAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
