from typing import Annotated

from fastapi import APIRouter, Depends, Request, WebSocket
from pydantic import UUID4
from slowapi import Limiter
from slowapi.util import get_remote_address

from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.enums import UserPermissions
from consortium.api.models.websocket_ticket_models import WebsocketTicketModel
from consortium.server.exceptions.api_exceptions import (
    channels_api_exceptions as api_excs,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ForbiddenError,
    InternalServerError,
    MethodNotAllowedError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from consortium.server.exceptions.service_exceptions import (
    channels_service_exceptions as svc_excs,
)
from consortium.server.exceptions.service_exceptions.websocket_tickets_service_exceptions import (
    TooManyOutstandingWebsocketTicketsError,
)
from consortium.server.models.union_response_models import (
    RequestValidationErrorResponse,
)
from consortium.server.objects.user_objects import User
from consortium.server.server_dependencies import (
    Services,
    authenticate_websocket_connection,
    get_current_user,
    requires,
)
from consortium.server.services.websocket_tickets_service import (
    TICKET_TIME_TO_LIVE_SECONDS,
)

router = APIRouter(
    prefix="/api/ws",
    responses={
        401: {"description": "Unauthorized"},
        403: {"model": ForbiddenError().to_pydantic_model()},
        405: {"model": MethodNotAllowedError().to_pydantic_model()},
        500: {"model": InternalServerError().to_pydantic_model()},
    },
)
limiter = Limiter(key_func=get_remote_address)

# No logger is bound in this module by design. Routes here are a thin translation layer
# between HTTP and the services, so everything worth recording (a ticket issued, a
# redemption, a connection served, a service error) is logged by the service that performs
# it. Logging here as well would double every line under two logger names.

_TICKET_STORE_FULL_MESSAGE = (
    "A websocket ticket could not be issued because the server is holding too many "
    "outstanding tickets. Please try again in a moment."
)
_ticket_store_full_error = ServiceUnavailableError(
    message=_TICKET_STORE_FULL_MESSAGE,
)
_channel_not_found_error = api_excs.ChannelNotFoundError.from_consortium_exception(
    consortium_exception=svc_excs.ChannelNotFoundError(channel_id="string")
)


# The rate limit here is not about CPU: issuing a ticket is one random token and one dict
# insert. It is about the store's `MAX_OUTSTANDING_TICKETS` cap, which bounds the whole
# server rather than any one caller. Without a limit a single authenticated caller could
# spam issuance, fill that cap and starve every other user of tickets, so the limit is what
# keeps one caller from denying the endpoint to everybody else. 20 per minute leaves a
# caller holding at most a few tens of unredeemed tickets at once (tickets die after
# `TICKET_TIME_TO_LIVE_SECONDS`), which is orders of magnitude below the cap, while staying
# far above legitimate demand: a client needs exactly one ticket per handshake, so only page
# reloads and reconnect attempts spend from the budget.
# Either websocket permission admits a caller: a ticket authenticates one handshake to any
# websocket route, and each route checks its own permission again at the handshake.
# `requires` checks a single permission and stacking two would demand both, hence the
# explicit check in the route body.
@router.post(
    "/ticket",
    responses={
        200: {"model": WebsocketTicketModel},
        429: {"model": TooManyRequestsError().to_pydantic_model()},
        503: {"model": _ticket_store_full_error.to_pydantic_model()},
    },
    tags=["Websocket Tickets"],
    summary="Issue Websocket Ticket",
    description=(
        "Issue a short-lived, single-use ticket for the current session to connect to "
        "the events websocket or a channel websocket. Requires `USE_EVENTS_WEBSOCKET` "
        "or `USE_CHANNELS_WEBSOCKET`."
    ),
)
@limiter.limit("20/minute")
async def issue_websocket_ticket(
    request: Request,  # Declaring request here is necessary for the rate limiter
    user: Annotated[User, Depends(get_current_user)],
    services: Services,
) -> WebsocketTicketModel:
    if not any(
        services.authorization_service.has_permission(
            role_id=user.role.role_id, permission=permission
        )
        for permission in (
            UserPermissions.USE_EVENTS_WEBSOCKET,
            UserPermissions.USE_CHANNELS_WEBSOCKET,
        )
    ):
        raise ForbiddenError
    # The ticket is bound to the ID of the caller's own session, read off the `User` that
    # the authentication dependency resolved. The handshake path redeems the ticket back
    # into this ID and resolves it through `users_service.get_user_by_user_id`, so the
    # socket ends up serving the very session that asked for the ticket.
    try:
        ticket = services.websocket_tickets_service.issue_ticket(user_id=user.user_id)
    except TooManyOutstandingWebsocketTicketsError:
        # The cap is a server wide resource limit that a caller can do nothing about
        # except retry, so it is reported as a 503 rather than as a client error. The
        # response deliberately does not echo the cap or the current occupancy back. The
        # failure itself is already logged by the tickets service.
        raise ServiceUnavailableError(message=_TICKET_STORE_FULL_MESSAGE) from None

    return WebsocketTicketModel(
        ticket=ticket,
        time_to_live_seconds=TICKET_TIME_TO_LIVE_SECONDS,
    )


@router.websocket("/events")
async def websocket_endpoint(
    websocket: WebSocket,
    services: Services,
):
    # We cannot use the user dependency here because the Request object which the
    # `get_current_user` dependency uses to obtain the JWT value from the Authorization
    # header is not available in the websocket endpoint. Authentication and authorization
    # for the handshake therefore live in `authenticate_websocket_connection`, which is
    # shared by every websocket route and redeems the handshake's single credential (a
    # ticket in the query string, the only place a browser can put one) into one user
    # lookup and one permission check.
    # TODO: The websocket credential path is handled by that one helper, but the helper
    #  itself is still separate from the REST API's dependencies and from the
    #  authentication middleware. Unify all three so that authorization and authentication
    #  are decided in a single place across the REST API, middleware and websocket
    #  endpoints.
    user = authenticate_websocket_connection(
        websocket=websocket,
        user_permission=UserPermissions.USE_EVENTS_WEBSOCKET,
    )

    await websocket.accept()

    # `user` is handed on so the service can report the connection: this endpoint does no
    # logging of its own.
    await services.events_websocket_service.handle_connection(
        websocket=websocket, user=user
    )


@router.get(
    "/channels",
    dependencies=[requires(UserPermissions.USE_CHANNELS_WEBSOCKET)],
    responses={200: {"model": list[ChannelModel]}},
    tags=["Channels"],
    summary="Get All Channels",
    description=(
        "List every open channel with its metadata: what is open, attached or backed "
        "up, never what a channel is for."
    ),
)
async def get_all_channels(services: Services) -> list[ChannelModel]:
    return [
        ChannelModel(**channel.to_json())
        for channel in services.channels_service.list_channels()
    ]


@router.get(
    "/channels/{channel_id}",
    dependencies=[requires(UserPermissions.USE_CHANNELS_WEBSOCKET)],
    responses={
        200: {"model": ChannelModel},
        404: {"model": _channel_not_found_error.to_pydantic_model()},
        422: {"model": RequestValidationErrorResponse},
    },
    tags=["Channels"],
    summary="Get Channel By ID",
    description="Return the metadata of the specified open channel.",
)
async def get_channel_by_channel_id(
    channel_id: UUID4,
    services: Services,
) -> ChannelModel:
    try:
        channel = services.channels_service.get_channel(channel_id=channel_id)
    except svc_excs.ChannelNotFoundError as exc:
        raise api_excs.ChannelNotFoundError.from_consortium_exception(
            consortium_exception=exc
        ) from None
    return ChannelModel(**channel.to_json())


# Starlette dispatches by scope type, so this shares its path with the GET route above.
# The channel ID is taken as a plain string so that an unknown or malformed ID reaches the
# client as close code 4404 after accept, rather than as a handshake rejection.
@router.websocket("/channels/{channel_id}")
async def channel_websocket_endpoint(
    websocket: WebSocket,
    channel_id: str,
    services: Services,
):
    # Rejections here happen before accept, which a client sees as HTTP 403.
    user = authenticate_websocket_connection(
        websocket=websocket,
        user_permission=UserPermissions.USE_CHANNELS_WEBSOCKET,
    )

    await websocket.accept()

    await services.channels_websocket_service.handle_connection(
        websocket=websocket,
        user=user,
        channel_id=channel_id,
    )
