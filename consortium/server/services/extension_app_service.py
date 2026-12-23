from typing import TYPE_CHECKING, Annotated, Any, Literal

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, params, status
from loguru import logger
from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

from consortium.api.models.enums import UserPermissions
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
    from consortium.server.services.app_service import AppService
    from consortium.server.services.authorization_service import AuthorizationService
    from consortium.server.services.users_service import UsersService


class ExtensionHttpAuth:
    """Consortium JWT authentication and RBAC helpers for extension HTTP endpoints.

    Works on both `include_router()` routes and mounted FastAPI sub-applications
    without requiring extensions to import internal JWT configuration or rely on
    `request.app.state.services`.
    """

    def __init__(
        self,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ) -> None:
        self._users_service = users_service
        self._authorization_service = authorization_service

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
            return self._users_service.get_user_by_access_token(access_token)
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
        return self._authorization_service.has_permission(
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
    """An extension's facade for registering HTTP endpoints on the Consortium server.

    Available to every extension as `self.services.extension_app_service`. Call
    `include_router()` or `mount()` while the extension loads at server startup: in the
    `on_setup()` of a plugin or event hook, or the `__init__()` of a listener or agent
    template. Once the startup extensions finish loading, the server freezes HTTP
    configuration and rejects further registrations, so objects created while the server
    runs (listeners, agent generators, agent capabilities) cannot register endpoints.

    Every registration is attributed to the extension's label. Overlaps with another
    extension's namespace are refused, while a single extension may register nested
    paths under its own namespace. While the extension is not loaded or, for a plugin,
    not running, requests get HTTP 503 and websockets are refused.

    A request goes to the longest registered path that contains its own, whatever the
    registration order.
    """

    def __init__(
        self,
        extension_label: str,
        app_service: AppService,
        users_service: UsersService,
        authorization_service: AuthorizationService,
    ) -> None:
        self._extension_label = extension_label
        self._app_service = app_service
        # Built once per extension, so the `auth` dependencies are one stable callable
        # (FastAPI dedupes them and `dependency_overrides` matches them).
        self._auth = ExtensionHttpAuth(
            users_service=users_service,
            authorization_service=authorization_service,
        )
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )

    def __str__(self) -> str:
        return f"Extension App Service ({self._extension_label})"

    def __repr__(self) -> str:
        return f"ExtensionAppService(extension_label={self._extension_label!r})"

    @property
    def auth(self) -> ExtensionHttpAuth:
        """Returns Consortium JWT authentication and RBAC helpers for HTTP routes."""
        return self._auth

    @log_and_propagate_error_on_service_method
    def get_openapi_schema(self) -> dict[str, Any]:
        """Returns the OpenAPI schema of the server's API, as `/openapi.json` serves it.

        It includes the routes extensions added with `include_router()`, but only those
        registered so far: it is complete once the startup extensions have loaded, for
        example in the `lifespan` of a mount or while the server is running.

        Returns:
            The OpenAPI schema.

        Raises:
            AppNotPreparedError: If the server has not prepared an HTTP application yet.
        """
        return self._app_service.get_app().openapi()

    async def call_api(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Sends a request to the server's API from inside the server.

        This is an ASGI application, so it can be given to an ASGI client, such as
        `httpx2.ASGITransport(app=self.services.extension_app_service.call_api)`. The
        request is handled like one from the network: it needs an `Authorization`
        header, and the remote host lists apply to the `client` in `scope`. It can reach
        the endpoints of extensions too.

        Args:
            scope: The ASGI connection scope.
            receive: The ASGI receive callable.
            send: The ASGI send callable.

        Raises:
            AppNotPreparedError: If the server has not prepared an HTTP application yet.
        """
        await self._app_service.get_app()(scope, receive, send)

    @log_and_propagate_error_on_service_method
    def include_router(self, router: APIRouter, *, prefix: str) -> None:
        """Includes a FastAPI `APIRouter` attributed to this extension.

        Routes added with `include_router()` always require a logged-in Consortium user
        and are exposed in the server's OpenAPI schema (`/openapi.json`, `/docs`), which
        also makes them visible to schema consumers such as `consortium_mcp`. A
        websocket route needs a websocket ticket, as the events websocket does.

        The router answers every request under `prefix`, except under a longer path the
        extension also registered. `request.app` is an application of the router's own,
        not the server's.

        Args:
            router: Configured FastAPI `APIRouter` to register.
            prefix: Absolute, literal, non-reserved URL prefix (for example
                `"/my-plugin"`). Trailing slashes are stripped.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `prefix` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `prefix` is already registered or overlaps
                another extension's namespace, or if routes or OpenAPI operation IDs
                conflict.
        """
        self._app_service.include_router(
            router=router, extension_label=self._extension_label, prefix=prefix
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
        """Mounts an ASGI application attributed to this extension.

        Mounted applications are isolated from the server's OpenAPI schema. A single
        extension may register nested mounts under its own namespace: a request under
        `"/my-plugin/api"` goes to that mount, with its `auth` policy, rather than to
        one at `"/my-plugin"`, whichever was registered first.

        Args:
            path: Absolute, literal, non-reserved mount path (for example
                `"/my-plugin"`). Trailing slashes are stripped.
            app: Native ASGI application (such as `FastAPI`, `Starlette`,
                `StaticFiles`, or an MCP ASGI app).
            auth: Authentication policy for requests and websockets under this mount:
                `"required"` enforces Consortium auth (default): a JWT for a request, a
                websocket ticket for a websocket. `"public"` skips Consortium auth, and
                `"application"` delegates auth to the mounted app.
            lifespan: Optional explicit ASGI lifespan context manager entered with
                `app` during server HTTP startup and exited in reverse registration
                order on shutdown. If it raises, the error is logged and requests under
                this mount get HTTP 503.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `path` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `path` is already registered or overlaps
                another extension's namespace.
            AppServiceError: If `auth` is not a recognized policy value.
        """
        self._app_service.mount(
            path=path,
            app=app,
            extension_label=self._extension_label,
            auth=auth,
            lifespan=lifespan,
        )
