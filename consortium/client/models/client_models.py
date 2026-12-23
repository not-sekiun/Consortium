from datetime import datetime

from pydantic import BaseModel, ConfigDict, SecretStr


class ClientConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    username: str
    password: SecretStr
    remote_host: str
    remote_port: int
    use_tls: bool = False
    tls_ca_file: str | None = None


class Release(BaseModel):
    version: str
    codename: str  # codenames are reserved for every feature release
    datetime_released: datetime | None
