from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from consortium.client.models.alias_models import AliasesConfig
from consortium.client.models.logging_models import LoggingConfig
from consortium.terminal.support import ColorSetting, SymbolsSetting

# One word, so it can be typed in a command. The harness has the same rule.
type ServerName = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")]


class ServerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    username: str
    password: SecretStr
    remote_host: str
    remote_port: int
    use_tls: bool = False
    tls_ca_file: str | None = None


class TerminalConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    color: ColorSetting = "auto"
    symbols: SymbolsSetting = "auto"


# The whole of client_config.yaml.
class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    # The first is connected to at startup, unless --server names another.
    servers: dict[ServerName, ServerConfig] = Field(default_factory=dict)
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    aliases: AliasesConfig = Field(default_factory=AliasesConfig)


class Release(BaseModel):
    version: str
    codename: str  # codenames are reserved for every feature release
    datetime_released: datetime | None
