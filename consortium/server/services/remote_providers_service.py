import uuid

from loguru import logger

from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.remote_provider_objects import RemoteProviderSession
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)


# Knows nothing of gRPC, which is an optional dependency: the gRPC server calls it.
class RemoteProvidersService:
    def __init__(self):
        self._sessions: dict[uuid.UUID, RemoteProviderSession] = {}
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "Remote Providers Service"

    def __repr__(self) -> str:
        return "RemoteProvidersService()"

    @log_and_propagate_error_on_service_method
    def get_all_remote_provider_sessions(self) -> list[RemoteProviderSession]:
        return list(self._sessions.values())

    @log_and_propagate_error_on_service_method
    def add_remote_provider_session(self, session: RemoteProviderSession) -> None:
        self._sessions[session.session_id] = session
        self._logger.info(
            "Remote provider {} connected from {}", session, session.remote_address
        )

    @log_and_propagate_error_on_service_method
    def remove_remote_provider_session(self, session: RemoteProviderSession) -> None:
        del self._sessions[session.session_id]
        self._logger.info("Remote provider {} disconnected", session)
