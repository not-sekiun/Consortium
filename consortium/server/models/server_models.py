from collections.abc import Sequence
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator

from consortium.server.models.config_path_types import ProjectFilePath


class ServerConfigModel(BaseModel):
    model_config = ConfigDict(frozen=True)

    local_host: str = "0.0.0.0"
    local_port: int = 9999
    remote_host_whitelist: Sequence[str] = ()
    remote_host_blacklist: Sequence[str] = ()
    server_header: str | None = None
    # Relative paths are resolved from the project root before file validation.
    ssl_keyfile: ProjectFilePath | None = None
    ssl_certfile: ProjectFilePath | None = None
    # SQLAlchemy async connection string. When None (or when setup fails), falls back
    # to an in-memory aiosqlite database.
    database: str | None = None
    # TODO: Implement in server and add as an option to config file
    # load_framework_plugins: bool = True
    # load_framework_listener_profiles: bool = True
    # load_framework_agent_profiles: bool = True
    # load_framework_event_hooks: bool = True

    @field_validator("remote_host_whitelist", "remote_host_blacklist", mode="after")
    @classmethod
    def _freeze_host_sequences(cls, value: Sequence[str]) -> tuple[str, ...]:
        return tuple(value)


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
