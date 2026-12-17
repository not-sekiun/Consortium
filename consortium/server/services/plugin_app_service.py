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

        Validates the `Authorization: Bearer <token>` header against the server's JWT
        configuration and looks up the active session in `users_service`.

        Args:
            request: The incoming FastAPI request.

        Returns:
            The authenticated `User` associated with the Bearer token.

        Raises:
            HTTPException: 401 if the Bearer token is missing, invalid, expired, or
                belongs to no active user session.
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
        """Returns whether `user`'s role grants `permission`.

        Args:
            user: Authenticated Consortium user to check.
            permission: Permission required for the operation.

        Returns:
            `True` if `user`'s role includes `permission`, otherwise `False`.
        """
        services = self._get_services()
        return services.authorization_service.has_permission(
            role_id=user.role.role_id,
            permission=permission,
        )

    def require_permission(self, user: User, permission: UserPermissions) -> None:
        """Raises HTTP 403 if `user`'s role does not grant `permission`.

        Args:
            user: Authenticated Consortium user to check.
            permission: Permission required for the operation.

        Raises:
            HTTPException: 403 if `user`'s role does not grant `permission`.
        """
        if not self.has_permission(user=user, permission=permission):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Missing required permission: {permission.value}",
            )

    def requires(self, permission: UserPermissions) -> params.Depends:
        """Returns a FastAPI dependency that enforces `permission` for the caller.

        Resolves the current user via `get_current_user` (raising HTTP 401 if
        unauthenticated) and verifies `permission` via `require_permission` (raising
        HTTP 403 if unauthorized).

        Args:
            permission: Permission required to access the route or router.

        Returns:
            A FastAPI `Depends` object suitable for route `dependencies=[...]` or
            parameter injection.
        """

        def _authorize(
            user: Annotated[User, Depends(self.get_current_user)],
        ) -> None:
            self.require_permission(user=user, permission=permission)

        return Depends(_authorize)


class ExtensionAppService:
    """The extension-facing view of the server's HTTP application.

    Available to extensions as `self.services.app_service`. It exposes no control over
    the server's HTTP lifecycle: its only use is `for_plugin`, which is how a plugin's
    `self.app_service` is made.
    """

    def __init__(self, app_service: AppService) -> None:
        self._app_service = app_service

    def __str__(self) -> str:
        return "Extension App Service"

    def __repr__(self) -> str:
        return "ExtensionAppService()"

    def for_plugin(self, plugin: BasePlugin) -> PluginAppService:
        """Returns the facade that registers HTTP endpoints owned by `plugin`."""
        return PluginAppService(plugin=plugin, app_service=self._app_service)


class PluginAppService:
    """A plugin's facade for registering HTTP endpoints on the Consortium server.

    Available to a plugin as `self.app_service`. Call `include_router()` or `mount()`
    during `on_setup()`; once startup plugins finish loading, the server freezes HTTP
    configuration and rejects further registrations.

    Every registration is attributed to the owning plugin. Cross-plugin namespace
    overlaps are refused, while a single plugin may register nested paths under its own
    namespace. Routes and mounts are matched in registration order (matching FastAPI
    and Starlette), so register narrower or protected mounts before broader mounts.
    """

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
        """Returns the current prepared FastAPI application instance.

        Returns:
            The active parent FastAPI application for this server run.

        Raises:
            AppNotPreparedError: If the server has not prepared an HTTP application yet.
        """
        return self._app_service.get_app()

    @log_and_propagate_error_on_service_method
    def include_router(self, router: APIRouter, *, prefix: str) -> None:
        """Includes a FastAPI `APIRouter` attributed to this plugin.

        Routes added with `include_router()` always require a logged-in Consortium user
        and are exposed in the server's parent OpenAPI schema (`/openapi.json`,
        `/docs`), which also makes them visible to schema consumers such as
        `consortium_mcp`.

        Routes and mounts are matched in registration order. Register routers before
        any broader catch-all mounts under the same plugin namespace.

        Args:
            router: Configured FastAPI `APIRouter` to register.
            prefix: Absolute, literal, non-reserved URL prefix (for example
                `"/my-plugin"`). Trailing slashes are stripped.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `prefix` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `prefix` overlaps another plugin's
                namespace, or if routes or OpenAPI operation IDs conflict.
        """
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
        """Mounts an ASGI application attributed to this plugin.

        Mounted applications are isolated from the server's parent OpenAPI schema.
        A single plugin may register nested mounts under its own namespace, and
        matching and mount `auth` policies follow registration order — always register
        narrower protected mounts (such as `"/my-plugin/api"`) before broader or
        `"public"` mounts (such as `"/my-plugin"`) so the broader mount does not
        shadow them.

        Args:
            path: Absolute, literal, non-reserved mount path (for example
                `"/my-plugin"`). Trailing slashes are stripped.
            app: Native ASGI application (such as `FastAPI`, `Starlette`,
                `StaticFiles`, or an MCP ASGI app).
            auth: Authentication policy for HTTP requests under this mount:
                `"required"` enforces Consortium JWT auth (default), `"public"` skips
                Consortium auth, and `"application"` delegates auth to the mounted app.
            lifespan: Optional explicit ASGI lifespan context manager entered with
                `app` during server HTTP startup and exited in reverse registration
                order on shutdown.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `path` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `path` duplicates a mount or overlaps
                another plugin's namespace.
            AppServiceError: If `auth` is not a recognized policy value.
        """
        self._app_service.mount(
            path=path, app=app, owner=self._plugin, auth=auth, lifespan=lifespan
        )
