from datetime import datetime

from pydantic import BaseModel


class ReleaseModel(BaseModel):
    """Server release details. `datetime_released` is `None` if the date is unknown."""

    version: str
    codename: str  # Code names are reserved for every feature release.
    datetime_released: datetime | None


class ServerConfigResponseModel(BaseModel):
    """Active server configuration with any database password redacted.

    File paths refer to the server's filesystem.
    """

    local_host: str
    local_port: int
    remote_host_whitelist: list[str]
    remote_host_blacklist: list[str]
    server_header: str | None
    ssl_keyfile: str | None
    ssl_certfile: str | None
    database: str | None
