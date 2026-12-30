import pathlib
from collections.abc import Sequence
from typing import Literal, Protocol

from pydantic import SecretStr


# Structural only: the server implements these with Pydantic models, which cannot
# subclass a protocol. Read-only, because the models are frozen.
class SSLConfigProtocol(Protocol):
    """The TLS files of the REST API."""

    @property
    def keyfile(self) -> pathlib.Path | None:
        """The private key."""

    @property
    def certfile(self) -> pathlib.Path | None:
        """The certificate."""


class SessionsConfigProtocol(Protocol):
    """The settings of user sessions."""

    @property
    def lifetime_hours(self) -> float:
        """How many hours after its login a session ends."""


class InMemoryAdminConfigProtocol(Protocol):
    """The ADMIN account created in an in-memory database, which starts empty."""

    @property
    def username(self) -> str:
        """The username of the account."""

    @property
    def password(self) -> SecretStr:
        """The password of the account."""


class DatabaseConfigProtocol(Protocol):
    """The settings of the database."""

    @property
    def url(self) -> str | None:
        """The SQLAlchemy async connection string, or `None` for an in-memory
        database.
        """

    @property
    def in_memory_admin(self) -> InMemoryAdminConfigProtocol:
        """The account created in an in-memory database."""


class GrpcSSLConfigProtocol(Protocol):
    """The TLS files of the gRPC server."""

    @property
    def keyfile(self) -> pathlib.Path | None:
        """The private key."""

    @property
    def certfile(self) -> pathlib.Path | None:
        """The certificate."""

    @property
    def client_ca_file(self) -> pathlib.Path | None:
        """What signs the certificates of remote providers. Only used by the auth mode
        `mtls`.
        """


class GrpcAuthConfigProtocol(Protocol):
    """How remote providers authenticate."""

    @property
    def mode(self) -> Literal["none", "token", "mtls"]:
        """The authentication mode."""

    @property
    def token(self) -> SecretStr | None:
        """The token. Only used by the mode `token`."""


class GrpcConfigProtocol(Protocol):
    """The settings of the gRPC server that remote providers connect to."""

    @property
    def enabled(self) -> bool:
        """Whether the gRPC server is started."""

    @property
    def local_host(self) -> str:
        """The address it listens on."""

    @property
    def local_port(self) -> int:
        """The port it listens on."""

    @property
    def heartbeat_timeout_seconds(self) -> float:
        """How long a provider may be silent, or pause a payload upload."""

    @property
    def max_payload_bytes(self) -> int:
        """The largest payload a provider may upload."""

    @property
    def ssl(self) -> GrpcSSLConfigProtocol:
        """The TLS files."""

    @property
    def auth(self) -> GrpcAuthConfigProtocol:
        """How providers authenticate."""


class ExtensionTimeoutsConfigProtocol(Protocol):
    """How long extensions get for each step, in seconds."""

    @property
    def setup(self) -> float:
        """For `on_setup()`."""

    @property
    def start(self) -> float:
        """To start."""

    @property
    def stop(self) -> float:
        """To stop, when an operator stops or unloads it."""

    @property
    def cancel(self) -> float:
        """To end once an operator cancels it."""

    @property
    def teardown(self) -> float:
        """For `on_teardown()`."""

    @property
    def shutdown(self) -> float:
        """To stop when the server shuts down, and again to end once it is cancelled for
        not stopping.
        """


class ExtensionsConfigProtocol(Protocol):
    """The settings of extensions."""

    @property
    def disabled_types(self) -> Sequence[str]:
        """The types of extensions that are not loaded at startup."""

    @property
    def timeouts(self) -> ExtensionTimeoutsConfigProtocol:
        """How long extensions get for each step."""


class ServerConfigProtocol(Protocol):
    """The `server` section of `server_config.yaml`."""

    @property
    def local_host(self) -> str:
        """The address the REST API listens on."""

    @property
    def local_port(self) -> int:
        """The port the REST API listens on."""

    @property
    def remote_host_whitelist(self) -> Sequence[str]:
        """The IP addresses and subnets that may connect. Empty allows all."""

    @property
    def remote_host_blacklist(self) -> Sequence[str]:
        """The IP addresses and subnets that may not connect."""

    @property
    def server_header(self) -> str | None:
        """The `Server` header of responses, or `None` to send none."""

    @property
    def rate_limiting(self) -> bool:
        """Whether to limit how often an address can log in and ask for websocket
        tickets.
        """

    @property
    def api_docs(self) -> str:
        """Who can open `/docs`, `/redoc` and `/openapi.json`: `public`, `authorized`,
        `local` or `none`.
        """

    @property
    def extensions(self) -> ExtensionsConfigProtocol:
        """The settings of extensions."""

    @property
    def ssl(self) -> SSLConfigProtocol:
        """The TLS files of the REST API."""

    @property
    def sessions(self) -> SessionsConfigProtocol:
        """The settings of user sessions."""

    @property
    def grpc(self) -> GrpcConfigProtocol:
        """The settings of the gRPC server."""

    @property
    def database(self) -> DatabaseConfigProtocol:
        """The settings of the database."""
