from fastapi import APIRouter
from pydantic import UUID4

from consortium.api.models.enums import TaskState, UserPermissions
from consortium.api.models.task_models import TaskModel, TaskSort
from consortium.framework.service_exceptions import (
    tasks_service_exceptions as svc_excs,
)
from consortium.server.exceptions.api_exceptions import (
    tasks_api_exceptions as api_excs,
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
    EventLogPagination,
    Services,
    requires,
)

router = APIRouter(
    prefix="/api/tasks",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
    tags=["Tasks"],
)

_task_not_found_error = api_excs.TaskNotFoundError.from_consortium_exception(
    consortium_exception=svc_excs.TaskNotFoundError(task_id="string")
)
_task_not_deletable_error = api_excs.TaskNotDeletableError.from_consortium_exception(
    consortium_exception=svc_excs.TaskNotDeletableError(
        task_str="'<command>' (<task_id>)",
        state=TaskState.RUNNING,
    )
)
_task_not_cancellable_error = (
    api_excs.TaskNotCancellableError.from_consortium_exception(
        consortium_exception=svc_excs.TaskNotCancellableError(
            task_str="'<command>' (<task_id>)",
            state=TaskState.SUCCEEDED,
        )
    )
)


@router.get(
    "",
    dependencies=[requires(UserPermissions.READ_ALL_TASKS)],
    responses={
        200: {"model": list[TaskModel]},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get All Tasks",
    description=(
        "List tasks, without event log entries. They can be filtered, searched by "
        "command, sorted and paged."
    ),
)
async def get_all_tasks(
    services: Services,
    collection_query: CollectionQuery,
    agent_id: UUID4 | None = None,
    status: TaskState | None = None,
    sort: TaskSort = "datetime_created",
) -> list[TaskModel]:
    try:
        tasks = await services.tasks.get_all(
            agent_id=agent_id,
            status=status,
            ids=collection_query.ids,
            id_prefix=collection_query.id_prefix,
            search=collection_query.search,
            sort=sort,
            limit=collection_query.limit,
            offset=collection_query.offset,
        )
    except svc_excs.TasksDatabaseError:
        raise InternalServerError() from None
    # Collection responses omit event entries so response size is bounded. The detail
    # endpoint provides limit/offset pagination for an individual task's event log.
    return [TaskModel.model_validate(task.to_json()) for task in tasks]


@router.get(
    "/{task_id}",
    dependencies=[requires(UserPermissions.READ_TASK)],
    responses={
        200: {"model": TaskModel},
        404: {"model": _task_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Get Task By ID",
    description="Return the specified task with a page of its event log entries.",
)
async def get_task(
    task_id: UUID4,
    services: Services,
    event_log_pagination: EventLogPagination,
) -> TaskModel:
    try:
        (
            task,
            event_log_page,
        ) = await services.tasks.get_with_event_log_page(
            task_id=task_id,
            limit=event_log_pagination.limit,
            offset=event_log_pagination.offset,
        )
    except svc_excs.TaskNotFoundError as exc:
        raise api_excs.TaskNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except svc_excs.TasksDatabaseError:
        raise InternalServerError() from None

    return TaskModel.model_validate(task.to_json(event_log_page=event_log_page))


@router.post(
    "/{task_id}/cancel",
    dependencies=[requires(UserPermissions.CANCEL_TASK)],
    status_code=202,
    responses={
        202: {},
        404: {"model": _task_not_found_error.to_pydantic_model()},
        409: {"model": _task_not_cancellable_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Cancel Task",
    description="Cancel the specified queued or running task.",
)
async def cancel_task(
    task_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.task_execution.cancel(task_id=task_id)
    except svc_excs.TaskNotFoundError as exc:
        raise api_excs.TaskNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except svc_excs.TaskNotCancellableError as exc:
        raise api_excs.TaskNotCancellableError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except svc_excs.TasksDatabaseError:
        raise InternalServerError() from None


@router.delete(
    "/{task_id}",
    dependencies=[requires(UserPermissions.DELETE_TASK)],
    status_code=204,
    responses={
        204: {},
        404: {"model": _task_not_found_error.to_pydantic_model()},
        409: {"model": _task_not_deletable_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    summary="Delete Task",
    description="Delete the specified task if its state permits deletion.",
)
async def delete_task(
    task_id: UUID4,
    services: Services,
) -> None:
    try:
        await services.tasks.delete(task_id=task_id)
    except svc_excs.TaskNotFoundError as exc:
        raise api_excs.TaskNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except svc_excs.TaskNotDeletableError as exc:
        raise api_excs.TaskNotDeletableError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    except svc_excs.TasksDatabaseError:
        raise InternalServerError() from None
