"""Errors raised by the `consortium.api` REST and websocket transports."""

from pydantic import JsonValue


class ConsortiumAPIError(Exception):
    """Base class of every error the REST and websocket transports raise."""


class RestAPIError(ConsortiumAPIError): ...


class RestAPIProtocolError(RestAPIError):
    def __init__(self, method: str, url: str, status_code: int, message: str):
        super().__init__(f"{method.upper()} {url}: HTTP {status_code}: {message}")


class InvalidServerRestAPILoginResponseError(RestAPIProtocolError):
    def __init__(
        self, remote_host: str, remote_port: int, username: str, status_code: int
    ):
        super().__init__(
            method="POST",
            url=f"http://{remote_host}:{remote_port}/api/login",
            status_code=status_code,
            message=(
                f"Failed to login to the server over its REST API at "
                f"{remote_host}:{remote_port} as '{username}'. Server did not return a "
                f"valid login response."
            ),
        )


class RestAPIAuthenticationError(RestAPIError): ...


class RestAPIAlreadyLoggedInError(RestAPIAuthenticationError):
    def __init__(self, remote_host: str, remote_port: int, username: str):
        super().__init__(
            f"Failed to login to the server over its REST API at "
            f"{remote_host}:{remote_port}. Client is already logged in as '{username}'.",
        )


class RestAPINotLoggedInError(RestAPIAuthenticationError):
    def __init__(self, remote_host: str, remote_port: int):
        super().__init__(
            "Failed to perform the requested operation over the server's REST API "
            f"at {remote_host}:{remote_port}. Client is not logged in to the server.",
        )


class InvalidRestAPICredentialsError(RestAPIAuthenticationError):
    def __init__(self, remote_host: str, remote_port: int, username: str):
        super().__init__(
            f"Failed to login to the server over its REST API at "
            f"{remote_host}:{remote_port} as '{username}'. Check that valid "
            f"credentials were provided.",
        )


class RestAPIConnectionError(RestAPIError):
    def __init__(self, method: str, url: str):
        super().__init__(
            f"Failed to make REST API request. "
            f"{method.upper()} {url}: REST API transport failed or timed out.",
        )


class RestAPIOperationError(RestAPIError):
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


class WebsocketsAPIError(ConsortiumAPIError): ...


class WebsocketsAPIConnectionError(WebsocketsAPIError): ...


class WebsocketsAPIReceiverError(WebsocketsAPIConnectionError):
    def __init__(self, message: str):
        super().__init__(f"The websocket receiver stopped: {message}")


class WebsocketsAPIAlreadyConnectedError(WebsocketsAPIConnectionError):
    def __init__(self):
        super().__init__(
            "Failed to connect to the server's websockets API. Client is already "
            "connected to the server over its websockets API (Disconnect from the "
            "server before attempting to reconnect).",
        )


class WebsocketsAPINotConnectedError(WebsocketsAPIConnectionError):
    def __init__(self):
        super().__init__(
            "Failed to perform the requested operation over the server's websockets API. "
            "Client is not connected to the server over its websockets API.",
        )


class WebsocketsAPIFailedToConnectError(WebsocketsAPIConnectionError):
    def __init__(self):
        super().__init__(
            "Failed to connect to the server over its websockets API. Either invalid "
            "credentials were provided or the server is not a valid Consortium "
            "server instance.",
        )


class WebsocketsAPIFailedToObtainTicketError(WebsocketsAPIConnectionError):
    def __init__(self, error_message: str):
        super().__init__(
            "Failed to connect to the server over its websockets API. The ticket the "
            "connection is authenticated with could not be obtained from the server's "
            "REST API (Check that the client session is still logged in to the server): "
            f"{error_message}",
        )


class WebsocketsAPITicketRejectedError(WebsocketsAPIConnectionError):
    def __init__(self):
        super().__init__(
            "Failed to connect to the server over its websockets API. The server "
            "rejected the ticket the connection was authenticated with (Tickets are "
            "single use and expire quickly, so reconnect to the server to authenticate "
            "with a newly issued one).",
        )


class InvalidServerWebsocketAPIResponseError(WebsocketsAPIError):
    def __init__(self):
        super().__init__(
            "Failed to perform the requested operation over the server's websockets "
            "API. Server did not return a valid response. The server is likely not a "
            "valid Consortium server instance.",
        )


class ServerWebsocketsAPIErrorResponseError(WebsocketsAPIError):
    def __init__(self, error_message: str):
        super().__init__(
            "Failed to perform the requested operation over the server's websockets "
            f"API. Server returned the following error response: {error_message}",
        )


class WebsocketsAPIHandlerAlreadyRunningError(WebsocketsAPIError):
    def __init__(self):
        super().__init__(
            "Failed to start the websockets API handler. The handler is already running.",
        )


class WebsocketsAPIHandlerNotRunningError(WebsocketsAPIError):
    def __init__(self):
        super().__init__(
            "Failed to stop the websockets API handler. The handler is not running.",
        )


class InvalidEventTypeError(WebsocketsAPIError):
    def __init__(self, event_type: str):
        super().__init__(
            "Failed to perform the requested operation. Invalid event type "
            f"'{event_type}' was provided.",
        )


class EventHandlerNotSubscribedError(WebsocketsAPIError):
    def __init__(self, event_type: str):
        super().__init__(
            "Failed to unsubscribe from the requested event. The provided event "
            f"handler was not registered for event type '{event_type}'.",
        )


class EventTypeNotSubscribedError(WebsocketsAPIError):
    def __init__(self, event_type: str):
        super().__init__(
            "Failed to unsubscribe from the requested event. The provided event type "
            f"'{event_type}' is not subscribed to by any event handlers at all.",
        )
