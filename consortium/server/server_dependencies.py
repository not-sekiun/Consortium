from dataclasses import dataclass
from typing import Annotated

from fastapi import (
    Depends,
    HTTPException,
    Query,
    Request,
    WebSocket,
    WebSocketException,
    params,
    status,
)
from fastapi.requests import HTTPConnection
from fastapi.security import OAuth2PasswordBearer

from consortium.api.models.enums import UserPermissions
from consortium.server.exceptions.api_exceptions.http_exceptions import ForbiddenError
from consortium.server.objects.user_objects import User
from consortium.server.server_services import ServerServices
from consortium.server.utils.http_utils import (
    get_logged_in_user,
    get_websocket_user,
    websocket_logger,
)

# Hard server-side ceiling on how many event log entries a single request may return.
# Event logs are held in memory, so this bounds response size and memory use regardless
# of what a client asks for. Requests above this value are capped to it rather than
# rejected, so callers that pass a large number to mean "everything" still succeed.
_MAX_EVENT_LOG_LIMIT = 1000

_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/login", auto_error=False)


def get_services(conn: HTTPConnection) -> ServerServices:
    return conn.app.state.services


Services = Annotated[ServerServices, Depends(get_services)]


# For the `exempt_when` of a rate limit.
def is_rate_limiting_disabled(request: Request) -> bool:
    services = get_services(conn=request)
    return not services.server_config_service.server_config.rate_limiting


@dataclass(frozen=True)
class EventLogPaginationParams:
    limit: int
    offset: int | None


def get_event_log_pagination(
    limit: Annotated[
        int,
        Query(
            gt=0,
            description=(
                "Maximum number of event log entries to return. Values above "
                f"{_MAX_EVENT_LOG_LIMIT} are capped to {_MAX_EVENT_LOG_LIMIT}."
            ),
        ),
    ] = 10,
    offset: Annotated[
        int | None,
        Query(
            description=(
                "Starting position in the event log. Negative values offset from the "
                "end. If None, returns the tail (last limit entries)."
            ),
        ),
    ] = None,
) -> EventLogPaginationParams:
    return EventLogPaginationParams(
        limit=min(limit, _MAX_EVENT_LOG_LIMIT),
        offset=offset,
    )


EventLogPagination = Annotated[
    EventLogPaginationParams,
    Depends(get_event_log_pagination),
]


# The middleware has already checked a request's session, but before the request body was
# read, and the session can end while the body arrives. So it is checked again here.
#
# This and the permission check below are async so that they run on the event loop: FastAPI
# runs plain functions in worker threads, and redeeming a websocket ticket relies on
# nothing else touching the ticket store at the same time.
async def get_current_user(
    conn: HTTPConnection,
    services: Services,
    # Unused: declares the login scheme in the OpenAPI schema.
    _: Annotated[str | None, Depends(_oauth2_scheme)],
) -> User:
    if isinstance(conn, WebSocket):
        return get_websocket_user(websocket=conn)
    user = get_logged_in_user(conn=conn, users_service=services.users_service)
    if user is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED)
    return user


# Lets a user in whose role holds any one of the permissions. A route that needs several
# permissions uses `requires` once for each.
class AuthorizeUserRequest:
    def __init__(self, user_permissions: tuple[UserPermissions, ...]):
        self._user_permissions = user_permissions

    async def __call__(
        self,
        conn: HTTPConnection,
        user: Annotated[User, Depends(get_current_user)],
        services: Services,
    ) -> None:
        if any(
            services.authorization_service.has_permission(
                role_id=user.role.role_id, permission=user_permission
            )
            for user_permission in self._user_permissions
        ):
            return
        if isinstance(conn, WebSocket):
            websocket_logger.debug(
                f"Rejected WebSocket connection attempt because the user '{user}' had "
                f"insufficient permissions.",
            )
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
        raise ForbiddenError


def requires(user_permission: UserPermissions) -> params.Depends:
    return Depends(AuthorizeUserRequest(user_permissions=(user_permission,)))


def requires_any(user_permissions: tuple[UserPermissions, ...]) -> params.Depends:
    return Depends(AuthorizeUserRequest(user_permissions=user_permissions))
