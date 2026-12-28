from abc import abstractmethod
from typing import TYPE_CHECKING, Any, Literal, Protocol

from consortium.api.models.enums import UserPermissions

if TYPE_CHECKING:
    from fastapi import APIRouter, Request, params
    from starlette.types import ASGIApp, Lifespan, Receive, Scope, Send

    from consortium.framework.objects.user_objects import UserProtocol


class ExtensionHttpAuthProtocol(Protocol):
    """Consortium JWT authentication and RBAC helpers for extension HTTP endpoints.

    Works on both `include_router()` routes and mounted FastAPI sub-applications
    without requiring extensions to import internal JWT configuration or rely on
    `request.app.state.services`.
    """

    @abstractmethod
    def get_current_user(self, request: Request) -> UserProtocol:
        """FastAPI dependency that resolves the authenticated Consortium user.

        Validates the `Authorization: Bearer <token>` header against the server's JWT
        configuration and looks up the active session in `users_service`.

        Args:
            request: The incoming FastAPI request.

        Returns:
            The authenticated user associated with the Bearer token.

        Raises:
            HTTPException: 401 if the Bearer token is missing, invalid, expired, or
                belongs to no active user session.
        """

    @abstractmethod
    def has_permission(self, user: UserProtocol, permission: UserPermissions) -> bool:
        """Returns whether `user`'s role grants `permission`.

        Args:
            user: Authenticated Consortium user to check.
            permission: Permission required for the operation.

        Returns:
            `True` if `user`'s role includes `permission`, otherwise `False`.
        """

    @abstractmethod
    def require_permission(
        self, user: UserProtocol, permission: UserPermissions
    ) -> None:
        """Raises HTTP 403 if `user`'s role does not grant `permission`.

        Args:
            user: Authenticated Consortium user to check.
            permission: Permission required for the operation.

        Raises:
            HTTPException: 403 if `user`'s role does not grant `permission`.
        """

    @abstractmethod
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


class ExtensionAppServiceProtocol(Protocol):
    """An extension's facade for registering HTTP endpoints on the Consortium server.

    Available to every extension as `self.services.extension_app_service`. Call
    `include_router()` or `mount()` while the extension loads at server startup: in the
    `on_setup()` of a plugin or event hook, or the `__init__()` of a listener template,
    agent template or agent handler. Once the startup extensions finish loading, the
    server freezes HTTP configuration and rejects further registrations, so objects
    created while the server runs (listeners, agent generators, agent capabilities)
    cannot register endpoints.

    Every registration is attributed to the extension's label. Overlaps with another
    extension's namespace are refused, while a single extension may register nested
    paths under its own namespace. While the extension is not loaded or, for a plugin,
    not running, requests get HTTP 503 and websockets are refused.

    A request goes to the longest registered path that contains its own, whatever the
    registration order.
    """

    @property
    @abstractmethod
    def auth(self) -> ExtensionHttpAuthProtocol:
        """Returns Consortium JWT authentication and RBAC helpers for HTTP routes."""

    @abstractmethod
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

    @abstractmethod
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

    @abstractmethod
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

    @abstractmethod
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
