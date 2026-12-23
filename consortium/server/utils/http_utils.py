import pathlib
import shutil
import tempfile
from typing import TYPE_CHECKING

import jwt
from fastapi import WebSocketException, status
from fastapi.responses import FileResponse
from fastapi.security.utils import get_authorization_scheme_param
from loguru import logger
from starlette.background import BackgroundTask

from consortium.server.exceptions.api_exceptions.repository_api_exceptions import (
    UnsyncedRepositoryResourceError,
)
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
    UserIDNotFoundError,
)
from consortium.server.exceptions.service_exceptions.websocket_tickets_service_exceptions import (
    InvalidWebsocketTicketError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)

# `ServerServices` must stay a type-only import: the server services import this module.
if TYPE_CHECKING:
    from fastapi import WebSocket
    from fastapi.requests import HTTPConnection
    from fastapi.routing import APIRoute

    from consortium.server.objects.artifact_objects import Artifact
    from consortium.server.objects.asset_objects import Asset
    from consortium.server.objects.payload_objects import Payload
    from consortium.server.objects.user_objects import User
    from consortium.server.server_services import ServerServices
    from consortium.server.services.users_service import UsersService

# The name of the query parameter a websocket handshake presents its ticket in. A query
# parameter is the only place a browser can put a credential on a handshake: it can set
# neither request headers nor a body there.
_WEBSOCKET_TICKET_QUERY_PARAMETER = "ticket"

# Bound with the websocket events logger type so that handshake rejection messages keep
# the colorized terminal treatment they had while this logic lived inside the events
# websocket endpoint.
# The logger name is deliberately route agnostic: it serves any websocket route, not only
# the events socket.
websocket_logger = logger.bind(
    logger_name="Websocket Authentication",
    logger_type=LoggerType.WEBSOCKET_EVENTS_API_LOGGER,
)


# The one place a request's JSON Web Token is turned into the session it belongs to.
# Returns None for every request that is not logged in, whatever the reason.
def get_logged_in_user(
    conn: HTTPConnection, users_service: UsersService
) -> User | None:
    scheme, encoded_json_web_token = get_authorization_scheme_param(
        authorization_header_value=conn.headers.get("authorization")
    )
    if scheme.lower() != "bearer":
        return None
    try:
        decoded_json_web_token = jwt.decode(
            jwt=encoded_json_web_token,
            key=JSON_WEB_TOKEN_SECRET_KEY,
            algorithms=JSON_WEB_TOKEN_ALGORITHMS,
            options={"require": ["sub"]},
        )
        return users_service.get_user_by_access_token(
            access_token=decoded_json_web_token["sub"]
        )
    except jwt.InvalidTokenError, UserAccessTokenNotFoundError:
        return None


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
        websocket_logger.debug(
            "Failed to authorize the WebSocket connection request. The user ID the "
            "ticket was issued for belongs to no logged-in session.",
        )
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION) from None


def _resolve_websocket_user_id(
    websocket: WebSocket,
    services: ServerServices,
) -> str:
    ticket = websocket.query_params.get(_WEBSOCKET_TICKET_QUERY_PARAMETER)
    # A ticket is the only credential a handshake can present. Anything else a caller sends
    # (an Authorization header in particular, which the REPL client used to authenticate
    # with before it moved to tickets) is ignored entirely, so a handshake without a ticket
    # is rejected here rather than falling back to a second credential source. One path
    # means a bad or replayed ticket can never be masked by another credential the caller
    # happened to also carry, and the single-use guarantee stays observable.
    if ticket is None:
        websocket_logger.debug(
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
        websocket_logger.debug(
            "Failed to authorize the WebSocket connection request. The ticket provided "
            "in the query string could not be redeemed.",
        )
        raise WebSocketException(code=status.WS_1008_POLICY_VIOLATION) from None

    websocket_logger.debug(
        "Received WebSocket connection request with a redeemed ticket.",
    )
    return user_id


def use_route_name_as_operation_id(route: APIRoute) -> str:
    # FastAPI's default operationId is `{route.name}_{path}_{method}`, which makes
    # OpenAPI client generators emit long, mangled method names like
    # `get_all_agents_api_agents_all_get`. Returning just the route name yields clean
    # client methods (`get_all_agents`). This is passed to FastAPI via
    # `generate_unique_id_function`. A route is named after its
    # handler function, so those names must be unique across the whole app.
    return route.name


# Blocks while it packs a directory, so it must not be called on the event loop.
def create_repository_download_response(
    resource: Asset | Artifact | Payload,
) -> FileResponse:
    # Checked before any content is touched. Without this a resource whose file or
    # directory was removed from the repository directory out of band fails deeper
    # in: `shutil.make_archive` raises while packing a directory that is not there,
    # and `FileResponse` raises inside Starlette once the response is already being
    # sent, past the point where the route could report anything at all.
    if not resource.exists_on_disk:
        raise UnsyncedRepositoryResourceError(
            resource_id=str(resource.resource_id),
        )

    # A resource's name is operator supplied and reaches both a filesystem join
    # inside the temporary directory below and the `Content-Disposition` header, so a
    # name carrying path separators or `..` would otherwise escape that directory and
    # name the download outside of it. A resource is only ever served as a single
    # file, so only the last component of the name can mean anything here, and a name
    # with no usable last component falls back to the resource ID. Windows path
    # semantics are used regardless of the host platform because they treat both
    # separators, and a drive prefix, as significant, so the name is stripped the same
    # way whichever platform the name was authored on and the server runs on.
    download_name = pathlib.PureWindowsPath(resource.name).name
    if download_name in ("", ".", ".."):
        download_name = str(resource.resource_id)

    if resource.is_directory:
        temp_dir = tempfile.TemporaryDirectory()
        # `make_archive` returns the path it actually wrote, which is the base name
        # with the format's extension appended. That is taken rather than rebuilt
        # here, because rebuilding it with `with_suffix` replaces a trailing dotted
        # segment instead of appending one, and so points at a file that was never
        # written for any directory whose name contains a period.
        archive_file_path = shutil.make_archive(
            base_name=str(pathlib.Path(temp_dir.name, download_name).resolve()),
            format="zip",
            root_dir=resource.path,
        )
        return FileResponse(
            path=archive_file_path,
            # A directory is only ever sent as an archive of itself, so the archive's
            # own extension is added to the download name here.
            filename=f"{download_name}.zip",
            # Only delete the temporary directory AFTER the file has been
            # completely sent.
            background=BackgroundTask(temp_dir.cleanup),
        )
    else:
        return FileResponse(
            path=str(resource.path),
            filename=download_name,
        )
