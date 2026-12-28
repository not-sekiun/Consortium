from loguru import logger

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.services.server_config_service import (
    ServerConfigServiceProtocol,
)
from consortium.server.models.server_models import ServerConfigModel


class ServerConfigService(ServerConfigServiceProtocol):
    def __init__(self, server_config: ServerConfigModel) -> None:
        # Re-validate once so nested host sequences are guaranteed to be frozen tuples
        # even if the caller produced `server_config` via `model_copy(update=...)`.
        self._server_config = ServerConfigModel.model_validate(
            server_config.model_dump()
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Server Config Service"

    def __repr__(self) -> str:
        return f"ServerConfigService(server_config={self._server_config!r})"

    @property
    def server_config(self) -> ServerConfigModel:
        return self._server_config
