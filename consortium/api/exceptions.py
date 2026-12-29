"""Errors raised by the `consortium.api` REST and websocket transports."""

from pydantic import JsonValue

from consortium.api.models.enums import UserPermissions
from consortium.api.models.event_models import EventsWebsocketErrorModel


class ConsortiumAPIError(Exception):
    """Base class for client errors defined by the REST and WebSocket APIs."""


class RestAPIError(ConsortiumAPIError):
    """Base class of errors raised by the REST client."""


class InvalidRestAPIPathParameterError(RestAPIError, ValueError):
    """Raised when a URL path parameter (such as a resource ID) is not a single path segment."""

    def __init__(self, name: str):
        super().__init__(f"Invalid {name}: must be a single path segment.")


class RestAPIProtocolError(RestAPIError):
    """Raised when a response has an unexpected status or does not validate."""

    def __init__(self, method: str, url: str, status_code: int, message: str):
        super().__init__(f"{method.upper()} {url}: HTTP {status_code}: {message}")


class InvalidServerRestAPILoginResponseError(RestAPIProtocolError):
    """Raised when a 2xx login response lacks the expected bearer token or status."""

    def __init__(
        self,
        url: str,
        remote_host: str,
        remote_port: int,
        username: str,
        status_code: int,
    ):
        super().__init__(
            method="POST",
            url=url,
            status_code=status_code,
            message=(
                f"Failed to login to the server over its REST API at "
                f"{remote_host}:{remote_port} as '{username}'. Server did not return a "
                f"valid login response."
            ),
        )


class RestAPIAuthenticationError(RestAPIError):
    """Base class of errors about the REST client's login state or credentials."""


class RestAPIAlreadyLoggedInError(RestAPIAuthenticationError):
    """Raised when `connect()` is called on a client that is already logged in."""

    def __init__(self, remote_host: str, remote_port: int, username: str):
        super().__init__(
            f"Failed to login to the server over its REST API at "
            f"{remote_host}:{remote_port}. Client is already logged in as '{username}'.",
        )


class RestAPINotLoggedInError(RestAPIAuthenticationError):
    """Raised when a REST call is made before `connect()` or after `disconnect()`."""

    def __init__(self, remote_host: str, remote_port: int):
        super().__init__(
            "Failed to perform the requested operation over the server's REST API "
            f"at {remote_host}:{remote_port}. Client is not logged in to the server.",
        )


class InvalidRestAPICredentialsError(RestAPIAuthenticationError):
    """Raised when login returns HTTP 401, including rate-limited attempts."""

    def __init__(self, remote_host: str, remote_port: int, username: str):
        super().__init__(
            f"Failed to login to the server over its REST API at "
            f"{remote_host}:{remote_port} as '{username}'. Check that valid "
            f"credentials were provided.",
        )


class RestAPIConnectionError(RestAPIError):
    """Raised when a REST request fails at the transport level or times out."""

    def __init__(
        self,
        method: str,
        url: str,
        reason: str = "REST API transport failed or timed out.",
    ):
        super().__init__(
            f"Failed to make REST API request. {method.upper()} {url}: {reason}",
        )


class RestAPITLSError(RestAPIConnectionError):
    """Raised when TLS is misconfigured or the server's certificate is not trusted."""

    def __init__(self, method: str, url: str, reason: str):
        super().__init__(method=method, url=url, reason=f"TLS failed: {reason}")


class RestAPIOperationError(RestAPIError):
    """Raised when the server answers a REST request with an error status.

    Attributes:
        status_code: HTTP status code of the response.
        code: Stable error identifier. The client uses `UNAUTHORIZED_ERROR`
            for HTTP 401 and `UNEXPECTED_ERROR_RESPONSE` for other error
            responses without a recognized error object.
        message: Human-readable description of the error.
        detail: Structured error detail, or `None` when absent. For
            `UNEXPECTED_ERROR_RESPONSE`, the `response_body` key holds the
            decoded JSON body or `None` if it could not be decoded.
    """

    def __init__(
        self,
        status_code: int,
        code: str,
        message: str,
        detail: JsonValue,
    ):
        self.status_code = status_code
        self.code = code
        self.message = message
        self.detail = detail

        super().__init__(
            f"Failed to make REST API request. HTTP {status_code} ({code}): {message}"
        )


class WebsocketsAPIError(ConsortiumAPIError):
    """Base class of errors raised by the websocket clients.

    Errors named `WebsocketsAPI...` can come from either client. Those only one of them
    raises derive from `WebsocketsEventsAPIError` or `WebsocketsChannelAPIError`.
    """


class WebsocketsAPIConnectionError(WebsocketsAPIError):
    """Base class of errors about connecting, or about not being connected."""


class WebsocketsAPIFailedToObtainTicketError(WebsocketsAPIConnectionError):
    """Raised when `connect()` could not obtain a ticket from the REST API."""

    def __init__(self, error_message: str):
        super().__init__(
            "Failed to connect to the server over its websockets API. The ticket the "
            "connection is authenticated with could not be obtained from the server's "
            "REST API (Check that the client session is still logged in to the server): "
            f"{error_message}",
        )


class WebsocketsAPIForbiddenError(WebsocketsAPIConnectionError):
    """Raised when the user's role lacks the permission for the connection."""

    def __init__(self, permission: UserPermissions):
        super().__init__(
            "Failed to connect to the server over its websockets API. Your role lacks "
            f"the {permission} permission.",
        )


class WebsocketsAPITicketRejectedError(WebsocketsAPIConnectionError):
    """Raised when the server rejects the handshake's ticket."""

    def __init__(self):
        super().__init__(
            "Failed to connect to the server over its websockets API. The server "
            "rejected the ticket the connection was authenticated with (Tickets are "
            "single use and expire quickly, so reconnect to the server to authenticate "
            "with a newly issued one).",
        )


class WebsocketsAPIFailedToConnectError(WebsocketsAPIConnectionError):
    """Raised when the websocket connection could not be made."""

    def __init__(self):
        super().__init__(
            "Failed to connect to the server over its websockets API. Either invalid "
            "credentials were provided or the server is not a valid Consortium "
            "server instance.",
        )


class WebsocketsAPIAlreadyConnectedError(WebsocketsAPIConnectionError):
    """Raised when `connect()` is called on a client that is already connected."""

    def __init__(self):
        super().__init__(
            "Failed to connect to the server's websockets API. Client is already "
            "connected to the server over its websockets API (Disconnect from the "
            "server before attempting to reconnect).",
        )


class WebsocketsAPINotConnectedError(WebsocketsAPIConnectionError):
    """Raised when an operation needs a connection and the client is not connected."""

    def __init__(self):
        super().__init__(
            "Failed to perform the requested operation over the server's websockets API. "
            "Client is not connected to the server over its websockets API.",
        )


class InvalidServerWebsocketAPIResponseError(WebsocketsAPIError):
    """Raised when a frame from the server does not validate or lacks expected data."""

    def __init__(self):
        super().__init__(
            "Failed to perform the requested operation over the server's websockets "
            "API. Server did not return a valid response. The server is likely not a "
            "valid Consortium server instance.",
        )


class WebsocketsEventsAPIError(WebsocketsAPIError):
    """Base class of errors only the events client raises."""


class WebsocketsEventsReceiverError(WebsocketsEventsAPIError):
    """Raised when the events connection fails: the socket dropped or the receiver stopped."""

    def __init__(self, message: str):
        super().__init__(f"The websocket receiver stopped: {message}")


class WebsocketsEventsConnectionLostError(WebsocketsEventsReceiverError):
    """Raised when the connection to the server drops or the server closes it."""

    def __init__(self):
        super().__init__("The connection to the server was lost.")


class WebsocketsEventsAccessRevokedError(WebsocketsEventsReceiverError):
    """Raised when the server closes the connection because access was revoked."""

    def __init__(self):
        super().__init__(
            "The server closed the connection because the session's access was revoked."
        )


class WebsocketsEventsErrorResponseError(WebsocketsEventsAPIError):
    """Raised when the server answers a websocket request with an error response.

    Attributes:
        errors: The errors in the response.
    """

    def __init__(self, errors: list[EventsWebsocketErrorModel]):
        self.errors = errors
        error_message = "\n".join(f"{error.code}: {error.message}" for error in errors)
        super().__init__(
            "Failed to perform the requested operation over the server's websockets "
            f"API. Server returned the following error response: {error_message}",
        )


class InvalidEventTypeError(WebsocketsEventsAPIError):
    """Raised when event handlers are requested for an event type that has none."""

    def __init__(self, event_type: str):
        super().__init__(
            "Failed to perform the requested operation. Invalid event type "
            f"'{event_type}' was provided.",
        )


class EventHandlerNotSubscribedError(WebsocketsEventsAPIError):
    """Raised when unsubscribing a handler that is not registered for the event type."""

    def __init__(self, event_type: str):
        super().__init__(
            "Failed to unsubscribe from the requested event. The provided event "
            f"handler was not registered for event type '{event_type}'.",
        )


class EventTypeNotSubscribedError(WebsocketsEventsAPIError):
    """Raised when unsubscribing from an event type that has no handlers."""

    def __init__(self, event_type: str):
        super().__init__(
            "Failed to unsubscribe from the requested event. The provided event type "
            f"'{event_type}' is not subscribed to by any event handlers at all.",
        )


class WebsocketsChannelAPIError(WebsocketsAPIError):
    """Base class of errors only the channel client raises."""


_CHANNEL_CLOSE_REASONS = {
    1000: "the server ended its direction",
    1003: (
        "the server refused a message (it was not a valid control message, or the "
        "channel does not carry that direction)"
    ),
    1006: "the connection was lost",
    1008: "the session ended or no longer holds the USE_CHANNELS_WEBSOCKET permission",
    1009: (
        "a message was larger than the channel's capacity, than the credit left or "
        "than 16 MiB"
    ),
    1011: "the server failed",
    1012: "the server is shutting down",
    4404: "no open channel has this ID",
    4409: "another peer is already attached",
    4410: (
        "the channel was disposed, nothing on the server reads its input any more, or "
        "its input was already ended"
    ),
}


class WebsocketsChannelClosedError(WebsocketsChannelAPIError):
    """Raised when a channel connection is closed abnormally, or when sending after it closed.

    Attributes:
        channel_id: The ID of the channel.
        close_code: The websocket close code, `1006` if the connection was lost without
            one.
    """

    def __init__(self, channel_id: str, close_code: int):
        self.channel_id = channel_id
        self.close_code = close_code
        reason = _CHANNEL_CLOSE_REASONS.get(close_code, "no reason is known for it")
        super().__init__(
            f"The connection to channel '{channel_id}' closed with code {close_code}: "
            f"{reason}."
        )


class WebsocketsChannelInputNotAcceptedError(WebsocketsChannelAPIError):
    """Raised when sending on a channel that takes no input from this client: its
    direction is `OUTPUT`, nothing on the server reads its input any more, or the input
    was already ended.

    Attributes:
        channel_id: The ID of the channel.
    """

    def __init__(self, channel_id: str):
        self.channel_id = channel_id
        super().__init__(f"Channel '{channel_id}' does not take input.")
