from datetime import datetime

from pydantic import BaseModel


# `datetime_released` is None in the case whereby the projected datetime of a
# particular release is unknown (such as for development versions, release candidates,
# or nightly builds of the framework).
class ReleaseModel(BaseModel):
    version: str
    codename: str  # Code names are reserved for every feature release.
    datetime_released: datetime | None


# The active server configuration as served by GET /api/server/config. Paths are plain
# strings because they name files on the server's disk, which a client cannot check, and
# `database` has any password redacted.
class ServerConfigResponseModel(BaseModel):
    local_host: str
    local_port: int
    remote_host_whitelist: list[str]
    remote_host_blacklist: list[str]
    server_header: str | None
    ssl_keyfile: str | None
    ssl_certfile: str | None
    database: str | None
