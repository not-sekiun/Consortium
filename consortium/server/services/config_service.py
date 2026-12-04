from dataclasses import dataclass

from consortium.server.models.server_models import ServerConfigModel


@dataclass(frozen=True)
class ConfigService:
    server_config: ServerConfigModel
