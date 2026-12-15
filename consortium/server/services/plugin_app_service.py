from typing import TYPE_CHECKING, Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, params, status
from loguru import logger
from starlette.types import ASGIApp, Lifespan

from consortium.api.models.enums import UserPermissions
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppNotPreparedError,
)
from consortium.server.exceptions.service_exceptions.users_service_exceptions import (
    UserAccessTokenNotFoundError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.user_objects import User
from consortium.server.server_jwt_config import (
    JSON_WEB_TOKEN_ALGORITHMS,
    JSON_WEB_TOKEN_SECRET_KEY,
)
from consortium.server.utils import log_and_propagate_error_on_service_method

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin
    from consortium.server.services.app_service import AppService


class PluginHttpAuth:
    """Consortium JWT authentication and RBAC helpers for plugin HTTP endpoints.

    Works on both `include_router()` routes and mounted FastAPI sub-applications
    without requiring plugins to import internal JWT configuration or rely on
    `request.app.state.services`.
    """

    def __init__(self, app_service: AppService, plugin: BasePlugin) -> None:
        self._app_service = app_service
        self._plugin = plugin

    def _get_services(self) -> Any:
        try:
            parent_app = self._app_service.get_app()
            services = getattr(parent_app.state, "services", None)
            if services is not None:
                return services
        except AppNotPreparedError:
            pass
        return self._plugin.services

    def get_current_user(self, request: Request) -> User:
        """FastAPI dependency that resolves the authenticated Consortium `User`.

        Raises:
            HTTPException: 401 if the Bearer token is missing, invalid, or belongs to
                no active user session.
        """
        auth_header = request.headers.get("authorization", "")
        scheme, _, token = auth_header.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required.",
            )
        try:
            decoded = jwt.decode(
                jwt=token,
                key=JSON_WEB_TOKEN_SECRET_KEY,
                algorithms=JSON_WEB_TOKEN_ALGORITHMS,
            )
            access_token = decoded["sub"]
            services = self._get_services()
            return services.users_service.get_user_by_access_token(access_token)
        except jwt.PyJWTError, KeyError, UserAccessTokenNotFoundError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid or expired session token.",
            ) from None

    def has_permission(self, user: User, permission: UserPermissions) -> bool:
        """Returns whether `user`'s role grants `permission`."""
        services = self._get_services()
        return services.authorization_service.has_permission(
            role_id=user.role.role_id,
            permission=permission,
        )

    def require_permission(self, user: User, permission: UserPermissions) -> None:
        """Raises HTTP 403 if `user`'s role does not grant `permission`."""
        if not self.has_permission(user=user, permission=permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {permission.value}",
            )

    def requires(self, permission: UserPermissions) -> params.Depends:
        """Returns a FastAPI dependency that enforces `permission` for the caller."""

        def _authorize(
            user: Annotated[User, Depends(self.get_current_user)],
        ) -> None:
            self.require_permission(user=user, permission=permission)

        return Depends(_authorize)


class PluginAppService:
    def __init__(self, plugin: BasePlugin, app_service: AppService) -> None:
        self._plugin = plugin
        self._app_service = app_service
        self._auth = PluginHttpAuth(app_service=app_service, plugin=plugin)
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Plugin App Service ({self._plugin})"

    def __repr__(self) -> str:
        return f"PluginAppService(plugin={self._plugin!r})"

    @property
    def auth(self) -> PluginHttpAuth:
        """Returns Consortium JWT authentication and RBAC helpers for HTTP routes."""
        return self._auth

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
