from typing import TYPE_CHECKING, Literal

from fastapi import APIRouter, FastAPI
from loguru import logger
from starlette.types import ASGIApp, Lifespan

from consortium.server.models.logging_models import LoggerType
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin
    from consortium.server.services.app_service import AppService


class PluginAppService:
    def __init__(self, plugin: BasePlugin, app_service: AppService) -> None:
        self._plugin = plugin
        self._app_service = app_service
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Plugin App Service ({self._plugin})"

    def __repr__(self) -> str:
        return f"PluginAppService(plugin={self._plugin!r})"

    @property
    def is_shutting_down(self) -> bool:
        """Returns whether the HTTP server is currently shutting down."""
        return self._app_service.is_shutting_down

    @log_and_propagate_error_on_service_method
    def get_app(self) -> FastAPI:
        """Returns the current prepared FastAPI application instance."""
        return self._app_service.get_app()

    @log_and_propagate_error_on_service_method
    def include_router(self, router: APIRouter, *, prefix: str) -> None:
        """Includes a FastAPI APIRouter attributed to this plugin."""
        self._app_service.include_router(
            router=router, owner=self._plugin, prefix=prefix
        )

    @log_and_propagate_error_on_service_method
    def mount(
        self,
        path: str,
        app: ASGIApp,
        *,
        auth: Literal["required", "public", "application"] = "required",
        lifespan: Lifespan | None = None,
    ) -> None:
        """Mounts an ASGI application attributed to this plugin."""
        self._app_service.mount(
            path=path, app=app, owner=self._plugin, auth=auth, lifespan=lifespan
        )
