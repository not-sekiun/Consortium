from pydantic import JsonValue

from consortium.client.exceptions.client_session_exceptions import (
    BaseClientSessionError,
)


class RestAPIError(BaseClientSessionError): ...


class RestAPIProtocolError(RestAPIError):
    def __init__(self, method: str, url: str, status_code: int, message: str):
        self.method = method.upper()
        self.url = url
        self.status_code = status_code
        super().__init__(f"{self.method} {url}: HTTP {status_code}: {message}")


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
            "credentials were provided.",
        )


class InvalidServerRestAPILoginResponseError(
    RestAPIProtocolError, RestAPIAuthenticationError
):
    def __init__(
        self, remote_host: str, remote_port: int, username: str, status_code: int
    ):
        super().__init__(
            method="POST",
            url=f"http://{remote_host}:{remote_port}/api/login",
            status_code=status_code,
            message=f"Failed to login to the server over its REST API at "
            f"{remote_host}:{remote_port} as '{username}'. Server did not return a "
            f"valid login response. Check that the server is a valid Consortium "
            f"server instance.",
        )


class RestAPIConnectionError(RestAPIError):
    def __init__(self, method: str, url: str, status_code: int | None = None):
        self.method = method.upper()
        self.url = url
        self.status_code = status_code
        super().__init__(
            f"{self.method} {url}: REST API transport failed or timed out.",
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

        super().__init__(f"HTTP {self.status_code} ({code}): {message}")
