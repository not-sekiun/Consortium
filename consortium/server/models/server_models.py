from collections.abc import Sequence
from datetime import datetime
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, SecretStr, field_validator

from consortium.server.models.config_path_types import ProjectFilePath
from consortium.server.models.extension_models import ExtensionType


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
    # The ADMIN account created in an in-memory database, which starts empty every time.
    in_memory_admin_username: str = "admin"
    in_memory_admin_password: SecretStr = SecretStr("admin")
    # Extensions of these types are not loaded at startup, whatever their manifests say.
    # "all", in place of the list or in it, stands for every type.
    disabled_extension_types: Sequence[ExtensionType] = ()

    @field_validator("disabled_extension_types", mode="before")
    @classmethod
    def _expand_all_extension_types(cls, value: Any) -> Any:
        if value == "all" or (isinstance(value, list) and "all" in value):
            # The other items stay, so a misspelt one is still reported.
            others = [] if value == "all" else [item for item in value if item != "all"]
            every_type = get_args(ExtensionType)
            return [*every_type, *(item for item in others if item not in every_type)]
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
