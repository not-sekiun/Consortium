from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from consortium.client.models.alias_models import AliasesConfig
from consortium.client.models.logging_models import LoggingConfigModel
from consortium.terminal.support import ColorSetting, SymbolsSetting


class ConnectionConfig(BaseModel):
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

    connection: ConnectionConfig
    terminal: TerminalConfig = Field(default_factory=TerminalConfig)
    logging: LoggingConfigModel = Field(default_factory=LoggingConfigModel)
    aliases: AliasesConfig = Field(default_factory=AliasesConfig)


class Release(BaseModel):
    version: str
    codename: str  # codenames are reserved for every feature release
    datetime_released: datetime | None
