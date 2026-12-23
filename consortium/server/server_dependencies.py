from dataclasses import dataclass
from typing import Annotated

from fastapi import (
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketException,
    params,
    status,
)
from fastapi.requests import HTTPConnection
from fastapi.security import OAuth2PasswordBearer
from loguru import logger

from consortium.api.models.enums import UserPermissions
from consortium.server.exceptions.api_exceptions.http_exceptions import ForbiddenError
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserIDNotFoundError,
)
from consortium.server.exceptions.service_exceptions.websocket_tickets_service_exceptions import (
    InvalidWebsocketTicketError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.user_objects import User
from consortium.server.server_services import ServerServices
from consortium.server.utils import get_logged_in_user

# The name of the query parameter a websocket handshake presents its ticket in. A query
# parameter is the only place a browser can put a credential on a handshake: it can set
# neither request headers nor a body there.
WEBSOCKET_TICKET_QUERY_PARAMETER = "ticket"

# Hard server-side ceiling on how many event log entries a single request may return.
# Event logs are held in memory, so this bounds response size and memory use regardless
# of what a client asks for. Requests above this value are capped to it rather than
# rejected, so callers that pass a large number to mean "everything" still succeed.
_MAX_EVENT_LOG_LIMIT = 1000

_oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/api/login", auto_error=False)

# Bound with the websocket events logger type so that handshake rejection messages keep
# the colorized terminal treatment they had while this logic lived inside the events
# websocket endpoint.
# The logger name is deliberately route agnostic: it serves any websocket route, not only
# the events socket.
_websocket_logger = logger.bind(
    logger_name="Websocket Authentication",
    logger_type=LoggerType.WEBSOCKET_EVENTS_API_LOGGER,
)


def get_services(conn: HTTPConnection) -> ServerServices:
    return conn.app.state.services


Services = Annotated[ServerServices, Depends(get_services)]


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


class AuthorizeUserRequest:
    def __init__(self, user_permission: UserPermissions):
        self._user_permission = user_permission

    async def __call__(
        self,
        conn: HTTPConnection,
        user: Annotated[User, Depends(get_current_user)],
        services: Services,
    ) -> None:
        if services.authorization_service.has_permission(
            role_id=user.role.role_id, permission=self._user_permission
        ):
            return
        if isinstance(conn, WebSocket):
            _websocket_logger.debug(
                f"Rejected WebSocket connection attempt because the user '{user}' had "
                f"insufficient permissions.",
            )
            raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
        raise ForbiddenError


def requires(user_permission: UserPermissions) -> params.Depends:
    return Depends(AuthorizeUserRequest(user_permission=user_permission))


# A handshake carries its credential in exactly one place, a ticket in the query string,
# because that is the only place a browser can put one (it can set neither headers nor a
# body on a handshake). This redeems the ticket into the user ID of the session it was
# issued for and resolves that session. The ticket is then spent, so it can be called only
# once for a connection.
#
# Raises `WebSocketException` with `WS_1008_POLICY_VIOLATION` on any failure. Every reason
# closes with that same code, as a missing permission does, and nothing distinguishes them
# to the client. The per-reason detail is written to the debug log instead, so operators
# can diagnose a failed handshake without the code becoming an oracle for callers.
def get_websocket_user(websocket: WebSocket) -> User:
    services: ServerServices = websocket.app.state.services
    user_id = _resolve_websocket_user_id(websocket=websocket, services=services)

    # A redeemed ticket is not on its own proof of a live session: the tickets service
    # stores the user ID as given and never revalidates it, so a ticket issued moments
    # before its session logged out still redeems. The lookup here is what turns the
    # redeemed ID back into an authenticated user, and its failure is what rejects a
    # handshake presenting a ticket for a session that has since ended.
    try:
        return services.users_service.get_user_by_user_id(user_id=user_id)
    except UserIDNotFoundError:
        _websocket_logger.debug(
            "Failed to authorize the WebSocket connection request. The user ID the "
            "ticket was issued for belongs to no logged-in session.",
        )
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION) from None


def _resolve_websocket_user_id(
    websocket: WebSocket,
    services: ServerServices,
) -> str:
    ticket = websocket.query_params.get(WEBSOCKET_TICKET_QUERY_PARAMETER)
    # A ticket is the only credential a handshake can present. Anything else a caller sends
    # (an Authorization header in particular, which the REPL client used to authenticate
    # with before it moved to tickets) is ignored entirely, so a handshake without a ticket
    # is rejected here rather than falling back to a second credential source. One path
    # means a bad or replayed ticket can never be masked by another credential the caller
    # happened to also carry, and the single-use guarantee stays observable.
    if ticket is None:
        _websocket_logger.debug(
            "Failed to authorize the WebSocket connection request. No ticket was "
            "provided in the query string.",
        )
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION)
    return _redeem_websocket_ticket(ticket=ticket, services=services)


def _redeem_websocket_ticket(
    ticket: str,
    services: ServerServices,
) -> str:
    try:
        user_id = services.websocket_tickets_service.redeem_ticket(ticket=ticket)
    except InvalidWebsocketTicketError:
        # Unknown, expired and already-redeemed tickets are indistinguishable by design in
        # the tickets service, and they stay indistinguishable here: the reason reaches
        # neither the close code nor the log line, and the ticket value is never logged.
        _websocket_logger.debug(
            "Failed to authorize the WebSocket connection request. The ticket provided "
            "in the query string could not be redeemed.",
        )
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION) from None

    _websocket_logger.debug(
        "Received WebSocket connection request with a redeemed ticket.",
    )
    return user_id
