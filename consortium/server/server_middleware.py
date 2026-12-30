import functools
import ipaddress
from collections.abc import Sequence
from http.client import responses
from typing import TYPE_CHECKING

from fastapi import Request, Response, WebSocket, WebSocketException, status
from fastapi.responses import JSONResponse
from loguru import logger
from starlette.datastructures import Headers
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send
from starlette.websockets import WebSocketClose

from consortium.api.models.enums import State
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ExtensionLabelNotFoundError,
)
from consortium.server.exceptions.api_exceptions.http_exceptions import (
    ContentTooLargeError,
    InternalServerError,
    NotFoundError,
    ServiceUnavailableError,
)
from consortium.server.utils.environment_utils import is_loopback_address
from consortium.server.utils.http_utils import get_logged_in_user, get_websocket_user

if TYPE_CHECKING:
    from consortium.server.server_services import ServerServices

_rest_api_logger = logger.bind(
    logger_name="REST API", logger_type=LoggerType.REST_API_LOGGER
)

# The longest password allowed takes about 12 KiB when percent-encoded.
_MAX_LOGIN_BODY_BYTES = 64 * 1024
# Requests carry settings and arguments. Files are uploaded as assets.
_MAX_BODY_BYTES = 1024 * 1024

# Swagger UI, ReDoc and the schema that both read.
_API_DOCS_PATHS = ("/openapi.json", "/docs", "/redoc")


# This middleware checks if the server is in the process of shutting down and if so
# returns an error response with a 503 Service Unavailable status code notifying the
# requester that the server is no longer willing to process any new requests
async def check_if_server_is_shutting_down(
    request: Request,
    call_next,
) -> JSONResponse | Response:
    if request.app.state.services.app.is_shutting_down:
        return JSONResponse(
            status_code=ServiceUnavailableError().status_code,
            content=ServiceUnavailableError().to_json(),
        )
    return await call_next(request)


# This middleware checks if the request is authenticated with a valid JSON Web Token. If
# the request is not authenticated, the server will respond with a 401 Unauthorized. The
# only exceptions to this are the /api/login endpoint which depending on whether the
# login is successful or not will return a 200 OK or a 401 Unauthorized response and the
# API docs, for the hosts that the `api_docs` setting serves them to without a login.
# `ExtensionDispatcher` checks the endpoints of extensions, which never get here.
async def check_if_request_is_authenticated(request: Request, call_next) -> Response:
    # Provide access to the endpoint /api/login for hosts that have yet to authenticate.
    if request.url.path == "/api/login" and request.method == "POST":
        return await call_next(request)
    elif request.url.path in _API_DOCS_PATHS and _can_open_api_docs_without_login(
        request
    ):
        # We manually do a check here to prevent the framework from automatically
        # raising a `HTTPException` with a 405 status code. Because we have registered
        # custom exception handlers for `HTTPException` at server_exception_handlers.py,
        # we want to return a manual 405 response here instead of a REST API error JSON
        # response which would be the default behavior upon raising `HTTPException`
        # with a 405 status code
        if request.method != "GET":
            return Response(status_code=405)
        return await call_next(request)
    else:
        user = get_logged_in_user(
            conn=request,
            users_service=request.app.state.services.users,
        )
        if user is None:
            return Response(status_code=401)
        # Only a user is told so. Anyone else gets the 401 of every other path, which does
        # not reveal that the server has API docs.
        if (
            request.url.path in _API_DOCS_PATHS
            and request.app.state.services.server_config.current.api_docs
            != "authorized"
        ):
            error = NotFoundError()
            return JSONResponse(status_code=error.status_code, content=error.to_json())
        return await call_next(request)


def _can_open_api_docs_without_login(request: Request) -> bool:
    access = request.app.state.services.server_config.current.api_docs
    return access == "public" or (
        access == "local" and is_loopback_address(request.client.host)
    )


# This middleware refuses a request with a body larger than the API has a use for. FastAPI
# reads the whole body before it checks the rate limit of a login or the permissions of a
# user, so nothing later can. Uvicorn holds a body to its declared `Content-Length`, and a
# chunked one declares no size.
async def check_request_body_size(request: Request, call_next) -> Response:
    # Uploads can be any size: they are written to disk as they are read.
    if request.method == "POST" and request.url.path == "/api/assets":
        return await call_next(request)
    is_login = request.url.path == "/api/login"
    if "transfer-encoding" not in request.headers and int(
        request.headers.get("content-length", 0)
    ) <= (_MAX_LOGIN_BODY_BYTES if is_login else _MAX_BODY_BYTES):
        return await call_next(request)
    if is_login:
        # Empty, like any other failed login.
        return Response(status_code=401)
    error = ContentTooLargeError()
    return JSONResponse(status_code=error.status_code, content=error.to_json())


# Sends every request for an extension's endpoint, HTTP or websocket, to the app of the
# extension that owns the path, and everything else on to the server's API. The lookup that
# picks the checks also picks the destination, so the two cannot disagree.
#
# It is installed as a middleware so that the request log and the host lists still wrap it,
# but it is where a request for an extension ends: neither the middleware inside it nor the
# server's own router sees one. A plain ASGI middleware, because `BaseHTTPMiddleware` passes
# websockets through without calling its dispatch function.
class ExtensionDispatcher:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._app(scope, receive, send)
            return

        services: ServerServices = scope["app"].state.services
        registration = services.app.find_registration_for_path(path=scope["path"])
        if registration is None:
            await self._app(scope, receive, send)
            return

        is_websocket = scope["type"] == "websocket"
        if registration.auth == "required" and not _is_logged_in(
            scope=scope, receive=receive, send=send
        ):
            refusal = (
                WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)
                if is_websocket
                else Response(status_code=401)
            )
            await refusal(scope, receive, send)
        elif (
            services.app.is_shutting_down
            or not services.app.is_available(registration=registration)
            or not _is_extension_serving(
                services=services, extension_label=registration.extension_label
            )
        ):
            error = ServiceUnavailableError()
            refusal = (
                WebSocketClose(code=status.WS_1013_TRY_AGAIN_LATER)
                if is_websocket
                else JSONResponse(
                    status_code=error.status_code, content=error.to_json()
                )
            )
            await refusal(scope, receive, send)
        else:
            lifespan_state = services.app.get_lifespan_state(registration=registration)
            scope["state"] = {**scope.get("state", {}), **lifespan_state}
            await registration.app(scope, receive, send)


# A request presents its session as a JSON Web Token, a websocket handshake as a ticket.
def _is_logged_in(scope: Scope, receive: Receive, send: Send) -> bool:
    if scope["type"] == "http":
        user = get_logged_in_user(
            conn=Request(scope),
            users_service=scope["app"].state.services.users,
        )
        return user is not None
    try:
        get_websocket_user(websocket=WebSocket(scope, receive=receive, send=send))
    except WebSocketException:
        return False
    return True


# Extensions that are not runnables serve while they are loaded.
def _is_extension_serving(services: ServerServices, extension_label: str) -> bool:
    try:
        extension = services.extensions.get_by_label(label=extension_label)
    except ExtensionLabelNotFoundError:
        return False
    return (
        not isinstance(extension, RunnableLifeCycle)
        or extension.status.state == State.RUNNING
    )


# This middleware checks the remote host address against the remote host whitelist or
# blacklist. If the host is not on the whitelist or is on the blacklist, the server will
# respond with an empty 403 Forbidden response, or refuse the handshake of a websocket.
#
# A plain ASGI middleware, unlike the others: `BaseHTTPMiddleware` passes websockets
# through without calling its dispatch function.
class RemoteHostMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan" or self._is_allowed(HTTPConnection(scope)):
            await self._app(scope, receive, send)
        elif scope["type"] == "websocket":
            await WebSocketClose(code=status.WS_1008_POLICY_VIOLATION)(
                scope, receive, send
            )
        else:
            await Response(status_code=403)(scope, receive, send)

    @staticmethod
    def _is_allowed(connection: HTTPConnection) -> bool:
        # Note: an empty whitelist does not mean that no one is on the whitelist, rather
        # it means that everyone is permitted.
        server_config = connection.app.state.services.server_config.current
        whitelist = server_config.remote_host_whitelist
        blacklist = server_config.remote_host_blacklist
        host = connection.client.host
        if whitelist and not _is_listed(host=host, hosts=whitelist):
            return False
        return not _is_listed(host=host, hosts=blacklist)


# Parsing takes much longer than matching, and every request is matched to every entry.
_parse_network = functools.lru_cache(maxsize=None)(ipaddress.ip_network)


def _is_listed(host: str, hosts: Sequence[str]) -> bool:
    return any(ipaddress.ip_address(host) in _parse_network(entry) for entry in hosts)


# This middleware logs the requests to and responses from the framework's REST API along
# with any internal server errors to the console and to log files located at
# data/server/logs. Because it logs errors, this middleware also acts as a catch-all
# exception handler for any unhandled exceptions that occur within the server and
# returns an error response with a 500 Internal Server Error status code when an
# unhandled exception occurs
#
# A plain ASGI middleware, because `BaseHTTPMiddleware` ends a response normally when its
# body fails half way, so the client takes what it got for all of it.
class RequestLogMiddleware:
    # Maps the first digit of an HTTP status code to its color in the console and to the
    # level it is logged at.
    _STYLES = {
        1: ("blue", "INFO"),
        2: ("green", "INFO"),
        3: ("blue", "INFO"),
        4: ("yellow", "WARNING"),
    }

    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        response_started = False

        async def send_and_log(message: Message) -> None:
            nonlocal response_started
            await send(message)
            if message["type"] == "http.response.start":
                response_started = True
                self._log_response(scope=scope, message=message)

        try:
            await self._app(scope, receive, send_and_log)
        except Exception as exc:
            if response_started:
                self._log(
                    scope=scope,
                    color="red",
                    level="ERROR",
                    outcome="Failed after the response had started",
                    exc=exc,
                )
                # The server closes the connection, which tells the client that the
                # response is not complete.
                raise
            error = InternalServerError()
            response = JSONResponse(
                status_code=error.status_code, content=error.to_json()
            )
            self._log(
                scope=scope,
                color="red",
                level="ERROR",
                outcome=f"500 Internal Server Error {len(response.body)}",
                exc=exc,
            )
            await response(scope, receive, send)

    def _log_response(self, scope: Scope, message: Message) -> None:
        status_code = message["status"]
        color, level = self._STYLES.get(status_code // 100, ("red", "ERROR"))
        # For empty responses like in the case of 204 on certain DELETE endpoints
        # `content-length` is entirely omitted
        content_length = Headers(raw=message["headers"]).get("content-length", 0)
        self._log(
            scope=scope,
            color=color,
            level=level,
            # An extension can answer with a code that has no standard phrase.
            outcome=f"{status_code} {responses.get(status_code, '')} {content_length}",
            exc=None,
        )

    @staticmethod
    def _log(
        scope: Scope, color: str, level: str, outcome: str, exc: Exception | None
    ) -> None:
        host, port = scope["client"]
        _rest_api_logger.opt(colors=True, exception=exc).log(
            level,
            f"{{}}:{{}} <bold><blue>{{}}</></> {{}} - <bold><{color}>{{}}</></>",
            host,
            port,
            scope["method"],
            scope["path"],
            outcome,
        )
