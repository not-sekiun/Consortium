from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import State, UserPermissions
from consortium.api.models.listener_models import ListenerModel, ListenerSort
from consortium.api.models.request_body_models import (
    CreateListenerRequestBodyModel,
    UpdateListenerRequestBodyModel,
)
from consortium.framework.framework_exceptions import (
    listener_templates_framework_exceptions,
    listeners_framework_exceptions,
)
from consortium.framework.service_exceptions import (
    listener_templates_service_exceptions as templates_svc_excs,
    listeners_service_exceptions as consortium_exceptions,
)
from consortium.server.exceptions.api_exceptions import (
    listener_templates_api_exceptions as templates_api_excs,
    listeners_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
)
from consortium.server.models.union_response_models import (
    ListenerStartConflictErrorResponse,
    ListenerStopConflictErrorResponse,
    ListenerTemplateOptionsValidationErrorResponse,
    ListenerUpdateValidationErrorResponse,
    RequestValidationErrorResponse,
)
from consortium.server.server_dependencies import (
    CollectionQuery,
    EventLogPagination,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/listeners",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Listeners"],
)

_listener_not_found_error = api_excs.ListenerNotFoundError.from_consortium_exception(
    consortium_exceptions.ListenerNotFoundError(listener_id="<listener_id>"),
)
_listener_already_running_error = (
    api_excs.ListenerAlreadyRunningError.from_consortium_exception(
        consortium_exception=listeners_framework_exceptions.ListenerAlreadyRunningError(
            runnable_str="<listener_string>",
        ),
    )
)
_listener_template_not_found_error = (
    templates_api_excs.ListenerTemplateNotFoundError.from_consortium_exception(
        consortium_exception=templates_svc_excs.ListenerTemplateIDNotFoundError(
            extension_id="<listener_template_id>"
        )
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_LISTENERS)],
    responses={
        200: {"model": list[ListenerModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Listeners",
    description=(
        "List listeners without event log entries. They can be filtered, searched "
        "by name and description, sorted and paged."
    ),
)
async def get_all_listeners(
    services: Services,
    collection_query: CollectionQuery,
    listener_type: str | None = None,
    status: State | None = None,
    sort: ListenerSort = "datetime_created",
) -> list[ListenerModel]:
    # Collection responses omit per-resource event log entries so the total response
    # stays bounded regardless of how many listeners exist. Use the detail endpoint to
    # page a specific listener's event log via limit/offset.
    listeners = services.listeners.get_all(
        listener_type=listener_type,
        status=status,
        ids=collection_query.ids,
        id_prefix=collection_query.id_prefix,
        search=collection_query.search,
        sort=sort,
        limit=collection_query.limit,
        offset=collection_query.offset,
    )
    return [
        ListenerModel(**listener.to_json(include_event_log_entries=False))
        for listener in listeners
    ]


@router.post(
    "",
    dependencies=[requires(UserPermissions.CREATE_LISTENER)],
    status_code=201,
    responses={
        201: {"model": ListenerModel},
        404: {"model": _listener_template_not_found_error.to_pydantic_model()},
        422: {"model": ListenerTemplateOptionsValidationErrorResponse},
    },
    summary="Create Listener",
    description="Create a listener from the specified template and supplied options.",
)
async def create_listener(
    create_listener_request_body: CreateListenerRequestBodyModel,
    services: Services,
) -> ListenerModel:
    try:
        listener = services.listeners.create(
            listener_template_id=create_listener_request_body.listener_template_id,
            parameters=create_listener_request_body.options,
            name=create_listener_request_body.name,
            description=create_listener_request_body.description,
        )
    except templates_svc_excs.ListenerTemplateNotFoundError as exc:
        raise templates_api_excs.ListenerTemplateNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        listener_templates_framework_exceptions.ListenerTemplateOptionNotFoundError
    ) as exc:
        raise templates_api_excs.ListenerTemplateOptionNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listener_templates_framework_exceptions.ListenerTemplateOptionValueValidationError as exc:
        raise templates_api_excs.ListenerTemplateOptionValueValidationError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listener_templates_framework_exceptions.MissingRequiredListenerTemplateOptionError as exc:
        raise templates_api_excs.MissingRequiredListenerTemplateOptionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        listener_templates_framework_exceptions.ListenerTemplateValidatingFunctionError
    ) as exc:
        raise templates_api_excs.ListenerTemplateValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return ListenerModel(**listener.to_json())


@router.get(
    "/{listener_id}",
    dependencies=[requires(UserPermissions.READ_LISTENER)],
    responses={
        200: {"model": ListenerModel},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Listener By ID",
    description="Return the specified listener with a page of its event log entries.",
)
async def get_listener(
    listener_id: UUID4,
    services: Services,
    event_log_pagination: EventLogPagination,
) -> ListenerModel:
    try:
        return ListenerModel(
            **services.listeners.get(listener_id).to_json(
                limit=event_log_pagination.limit,
                offset=event_log_pagination.offset,
            ),
        )
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None


@router.post(
    "/{listener_id}/start",
    dependencies=[requires(UserPermissions.START_LISTENER)],
    status_code=202,
    responses={
        202: {"model": ListenerModel},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        409: {"model": ListenerStartConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Start Listener",
    description="Request startup of the specified listener.",
)
async def start_listener(
    listener_id: UUID4,
    services: Services,
) -> ListenerModel:
    try:
        listener = await services.listeners.start(listener_id=listener_id)
    except listeners_framework_exceptions.ListenerStartError as exc:
        raise api_excs.ListenerStartError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerAlreadyRunningError as exc:
        raise api_excs.ListenerAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the listener's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None

    return ListenerModel(**listener.to_json())


@router.post(
    "/{listener_id}/stop",
    dependencies=[requires(UserPermissions.STOP_LISTENER)],
    status_code=202,
    responses={
        202: {"model": ListenerModel},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        409: {"model": ListenerStopConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Stop Listener",
    description="Request a graceful stop of the specified listener.",
)
async def stop_listener(
    listener_id: UUID4,
    services: Services,
) -> ListenerModel:
    try:
        listener = await services.listeners.stop(listener_id=listener_id)
    except listeners_framework_exceptions.ListenerStopError as exc:
        raise api_excs.ListenerStopError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerNotRunningError as exc:
        raise api_excs.ListenerNotRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the listener's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None

    return ListenerModel(**listener.to_json())


@router.post(
    "/{listener_id}/cancel",
    dependencies=[requires(UserPermissions.CANCEL_LISTENER)],
    status_code=202,
    responses={
        202: {"model": ListenerModel},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        409: {"model": ListenerStopConflictErrorResponse},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Cancel Listener",
    description="Cancel the specified running listener.",
)
async def cancel_listener(
    listener_id: UUID4,
    services: Services,
) -> ListenerModel:
    try:
        listener = await services.listeners.cancel(listener_id=listener_id)
    except listeners_framework_exceptions.ListenerStopError as exc:
        raise api_excs.ListenerStopError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerNotRunningError as exc:
        raise api_excs.ListenerNotRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerFatalError:
        # The generic body is the whole response: an extension bug is not something a
        # client can act on. The failure is recorded server side, and the listener's own
        # status carries the client-safe detail for anyone who asks for it.
        raise InternalServerError() from None

    return ListenerModel(**listener.to_json())


@router.patch(
    "/{listener_id}",
    dependencies=[requires(UserPermissions.UPDATE_LISTENER)],
    responses={
        200: {"model": ListenerModel},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        409: {"model": _listener_already_running_error.to_pydantic_model()},
        422: {"model": ListenerUpdateValidationErrorResponse},
    },
    summary="Update Listener",
    description="Update the name, description, or parameters of a stopped listener.",
)
async def update_listener(
    listener_id: UUID4,
    services: Services,
    update_listener_request_body: UpdateListenerRequestBodyModel,
) -> ListenerModel:
    name = update_listener_request_body.name
    description = update_listener_request_body.description
    parameters = update_listener_request_body.parameters

    try:
        listener = services.listeners.update(
            listener_id=listener_id,
            name=name,
            description=description,
            parameters=parameters,
        )
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerAlreadyRunningError as exc:
        raise api_excs.ListenerAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except consortium_exceptions.InvalidListenerParameterNameError as exc:
        raise api_excs.InvalidListenerParameterNameError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except consortium_exceptions.InvalidListenerParameterValueError as exc:
        raise api_excs.InvalidListenerParameterValueError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listener_templates_framework_exceptions.MissingRequiredListenerTemplateOptionError as exc:
        raise templates_api_excs.MissingRequiredListenerTemplateOptionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except (
        listener_templates_framework_exceptions.ListenerTemplateValidatingFunctionError
    ) as exc:
        raise templates_api_excs.ListenerTemplateValidatingFunctionError.from_consortium_exception(
            consortium_exception=exc,
        ) from None

    return ListenerModel(**listener.to_json())


@router.delete(
    "/{listener_id}",
    dependencies=[requires(UserPermissions.DELETE_LISTENER)],
    status_code=204,
    responses={
        204: {},
        404: {
            "model": _listener_not_found_error.to_pydantic_model(),
        },
        409: {"model": _listener_already_running_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Listener",
    description="Delete the specified stopped listener.",
)
async def delete_listener(
    listener_id: UUID4,
    services: Services,
) -> None:
    try:
        services.listeners.delete(listener_id=listener_id)
    except consortium_exceptions.ListenerNotFoundError as exc:
        raise api_excs.ListenerNotFoundError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
    except listeners_framework_exceptions.ListenerAlreadyRunningError as exc:
        raise api_excs.ListenerAlreadyRunningError.from_consortium_exception(
            consortium_exception=exc,
        ) from None
