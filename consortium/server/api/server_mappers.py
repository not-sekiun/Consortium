"""Maps the server's release and configuration to their wire models."""

from sqlalchemy.engine.url import make_url
from sqlalchemy.exc import ArgumentError

from consortium.api.models.server_models import ReleaseModel, ServerConfigResponseModel
from consortium.framework.objects.release_objects import (
    ReleaseFileModel,
)
from consortium.server.models.server_models import (
    ServerConfigModel,
)


def release_to_model(release: ReleaseFileModel) -> ReleaseModel:
    return ReleaseModel(
        version=release.version,
        codename=release.codename,
        datetime_released=release.datetime_released,
    )


def _redact_database_url(database: str) -> str:
    # Never expose database credentials through the API. The query is left out because it
    # can hold a password too, which `hide_password` does not cover.
    try:
        return make_url(database).set(query={}).render_as_string(hide_password=True)
    except ArgumentError:
        return "***"


def server_config_to_model(
    server_config: ServerConfigModel,
) -> ServerConfigResponseModel:
    return ServerConfigResponseModel(
        local_host=server_config.local_host,
        local_port=server_config.local_port,
        remote_host_whitelist=list(server_config.remote_host_whitelist),
        remote_host_blacklist=list(server_config.remote_host_blacklist),
        server_header=server_config.server_header,
        ssl_keyfile=str(server_config.ssl.keyfile)
        if server_config.ssl.keyfile is not None
        else None,
        ssl_certfile=str(server_config.ssl.certfile)
        if server_config.ssl.certfile is not None
        else None,
        database=_redact_database_url(server_config.database.url)
        if server_config.database.url is not None
        else None,
    )
