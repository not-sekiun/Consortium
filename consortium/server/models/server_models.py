import ipaddress
from collections.abc import Sequence
from datetime import datetime
from typing import Any, Literal, Self, get_args

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    field_validator,
    model_validator,
)

from consortium.api.models.user_account_models import USERNAME_PATTERN
from consortium.server.models.config_path_types import ProjectFilePath
from consortium.server.models.extension_models import ExtensionType
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.utils.environment_utils import is_loopback_address
from consortium.terminal.support import ColorSetting

# The models below mirror the sections of server_config.yaml. A misspelt setting is an
# error, and errors never repeat the values they are about, which can be credentials.
_CONFIG_SECTION = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class SSLConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    # Relative paths are resolved from the project root before file validation.
    keyfile: ProjectFilePath | None = None
    certfile: ProjectFilePath | None = None


# The ADMIN account created in an in-memory database, which starts empty every time.
class InMemoryAdminConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    username: str = Field(default="admin", pattern=f"^{USERNAME_PATTERN}$")
    password: SecretStr = Field(default=SecretStr("admin"), min_length=1)


class SessionsConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    # How long after its login a session ends. At most ten years, which keeps the expiry
    # a valid date.
    lifetime_hours: float = Field(default=24, gt=0, le=87_600)


class DatabaseConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    # SQLAlchemy async connection string. None uses an in-memory aiosqlite database.
    url: str | None = None
    in_memory_admin: InMemoryAdminConfigModel = InMemoryAdminConfigModel()


class GrpcSSLConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    keyfile: ProjectFilePath | None = None
    certfile: ProjectFilePath | None = None
    # Signs the certificates of remote providers. Only used by the auth mode "mtls".
    client_ca_file: ProjectFilePath | None = None


class GrpcAuthConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    mode: Literal["none", "token", "mtls"] = "none"
    # Only used by the mode "token".
    token: SecretStr | None = Field(default=None, min_length=1)


# For remote providers, which build agents outside the server.
class GrpcConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    enabled: bool = False
    local_host: str = "127.0.0.1"
    local_port: int = Field(default=50051, ge=1, le=65535)
    # Also how long a payload upload may pause.
    heartbeat_timeout_seconds: float = Field(default=30, gt=0)
    max_payload_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
    ssl: GrpcSSLConfigModel = GrpcSSLConfigModel()
    auth: GrpcAuthConfigModel = GrpcAuthConfigModel()

    @model_validator(mode="after")
    def _validate_ssl_and_auth(self) -> Self:
        if (self.ssl.keyfile is None) != (self.ssl.certfile is None):
            raise ValueError(
                "`ssl.keyfile` and `ssl.certfile` have to be set together."
            )
        # Without authentication, only this machine may reach the port.
        if self.auth.mode == "none" and not is_loopback_address(self.local_host):
            raise ValueError(
                "With the auth mode `none`, `local_host` has to be a loopback address, "
                "such as 127.0.0.1. Set `auth.mode` to `token` or `mtls` to listen on "
                "any other address."
            )
        if self.auth.mode != "none" and self.ssl.keyfile is None:
            raise ValueError(
                f"The auth mode `{self.auth.mode}` needs `ssl.keyfile` and "
                "`ssl.certfile`."
            )
        if self.auth.mode == "token" and self.auth.token is None:
            raise ValueError("The auth mode `token` needs `auth.token`.")
        if self.auth.mode == "mtls" and self.ssl.client_ca_file is None:
            raise ValueError("The auth mode `mtls` needs `ssl.client_ca_file`.")
        return self


class ServerConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    local_host: str = "0.0.0.0"
    local_port: int = 9999
    # IP addresses and subnets, such as 10.0.0.0/8.
    remote_host_whitelist: Sequence[str] = ()
    remote_host_blacklist: Sequence[str] = ()
    server_header: str | None = None
    # Whether to limit how often an address can log in and ask for websocket tickets.
    rate_limiting: bool = True
    # Extensions of these types are not loaded at startup, whatever their manifests say.
    # "all", in place of the list or in it, stands for every type.
    disabled_extension_types: Sequence[ExtensionType] = ()
    ssl: SSLConfigModel = SSLConfigModel()
    sessions: SessionsConfigModel = SessionsConfigModel()
    grpc: GrpcConfigModel = GrpcConfigModel()
    database: DatabaseConfigModel = DatabaseConfigModel()

    @field_validator("disabled_extension_types", mode="before")
    @classmethod
    def _expand_all_extension_types(cls, value: Any) -> Any:
        if value == "all" or (isinstance(value, list) and "all" in value):
            # The other items stay, so a misspelt one is still reported.
            others = [] if value == "all" else [item for item in value if item != "all"]
            every_type = get_args(ExtensionType)
            return [*every_type, *(item for item in others if item not in every_type)]
        return value

    # An entry that is neither would never match a client, so a blacklist would silently
    # let it in.
    @field_validator("remote_host_whitelist", "remote_host_blacklist")
    @classmethod
    def _validate_hosts(cls, value: Sequence[str]) -> Sequence[str]:
        for host in value:
            ipaddress.ip_network(host)
        return value

    @field_validator(
        "remote_host_whitelist",
        "remote_host_blacklist",
        "disabled_extension_types",
        mode="after",
    )
    @classmethod
    def _freeze_sequences(cls, value: Sequence[str]) -> tuple[str, ...]:
        return tuple(value)

    # Windows lets both listen on it, and gives some of the connections to the wrong one.
    @model_validator(mode="after")
    def _validate_ports(self) -> Self:
        if self.grpc.enabled and self.grpc.local_port == self.local_port:
            raise ValueError("gRPC needs another port than the REST API.")
        return self


# The server draws no symbols, so there is no setting for them.
class TerminalConfigModel(BaseModel):
    model_config = _CONFIG_SECTION

    color: ColorSetting = "auto"


# The whole of server_config.yaml. Only the loader and startup see it: they hand each
# section to what needs it.
class ServerConfigFileModel(BaseModel):
    model_config = _CONFIG_SECTION

    server: ServerConfigModel = ServerConfigModel()
    terminal: TerminalConfigModel = TerminalConfigModel()
    logging: LoggingConfigModel = LoggingConfigModel()


# The schema of the release.json file, loaded by the release service. Served to clients
# as `consortium.api.models.server_models.ReleaseModel`.
#
# `datetime_released` is None in the case whereby the projected datetime of a
# particular release is unknown (such as for development versions, release candidates,
# or nightly builds of the framework). This is reflected in the release.json file where
# the field is null. For every other full release, it will be a valid datetime
# object/ISO 8601 datetime string in the release.json file.
class ReleaseFileModel(BaseModel):
    version: str
    codename: str  # Code names are reserved for every feature release.
    datetime_released: datetime | None
