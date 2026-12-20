import asyncio
import uuid
from collections.abc import AsyncGenerator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

import uvicorn
from fastapi import APIRouter, FastAPI
from fastapi.routing import APIRoute, iter_route_contexts
from loguru import logger
from starlette._utils import get_route_path
from starlette.routing import BaseRoute, Match, Mount
from starlette.types import ASGIApp, Lifespan, Scope

from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppLifecycleError,
    AppNotPreparedError,
    AppRegistrationConflictError,
    AppServiceError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.services.channels_service import ChannelsService
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.utils import (
    log_and_propagate_error_on_service_method,
    use_route_name_as_operation_id,
)

if TYPE_CHECKING:
    from consortium.framework.plugins.base_plugin import BasePlugin


@dataclass(frozen=True)
class _HttpRegistration:
    owner: BasePlugin
    prefix: str
    router: APIRouter | None = None
    asgi_app: ASGIApp | None = None
    auth: Literal["required", "public", "application"] = "required"
    lifespan: Lifespan | None = None

    @property
    def owner_id(self) -> str:
        return str(self.owner.plugin_id)

    @property
    def owner_name(self) -> str:
        return f"{self.owner} [{self.owner.label}]"


# Uvicorn reads at most one message ahead of the app and delivers its shutdown
# disconnect through that same receive queue, then waits for every connection with no
# graceful timeout. A channel handler blocked delivering a client message into a full
# buffer never reads that disconnect, so shutdown would hang on it. Disposing every
# channel as shutdown begins wakes every channel handler first.
class _UvicornServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, channels_service: ChannelsService):
        super().__init__(config)
        self._channels_service = channels_service

    async def shutdown(self, sockets: list | None = None) -> None:
        for channel in self._channels_service.list_channels():
            self._channels_service.dispose(channel_id=channel.channel_id)
        await super().shutdown(sockets=sockets)


class AppService:
    """Manages the server's FastAPI application, plugin HTTP registrations, and Uvicorn lifecycle.

    Plugins normally interact with this service through the plugin-bound
    `PluginAppService` facade (`self.app_service`). Registrations made via
    `include_router()` and `mount()` are validated and buffered until `freeze()`
    attaches them to the FastAPI application in registration order.
    """

    def __init__(
        self,
        server_config_service: ServerConfigService,
        channels_service: ChannelsService,
    ) -> None:
        self._server_config_service = server_config_service
        self._channels_service = channels_service
        self._is_shutting_down = False
        self._app: FastAPI | None = None
        self._uvicorn_server: _UvicornServer | None = None
        self._frozen = False
        self._registrations: list[_HttpRegistration] = []
        self._logger = logger.bind(
            logger_name=str(self), logger_type=LoggerType.SERVICE_LOGGER
        )
        self._logger.debug("Started {}", self)

    def __str__(self) -> str:
        return "App Service"

    def __repr__(self) -> str:
        return "AppService()"

    @log_and_propagate_error_on_service_method
    def get_app(self) -> FastAPI:
        """Returns the current prepared FastAPI application instance.

        Returns:
            The active FastAPI application for this server run.

        Raises:
            AppNotPreparedError: If the server has not prepared an HTTP application yet.
        """
        if self._app is None:
            raise AppNotPreparedError(
                "The HTTP app has not been prepared. Register HTTP contributions "
                "during plugin startup after the server prepares its app."
            )
        return self._app

    def _get_configurable_app(self) -> FastAPI:
        app = self.get_app()
        if self._frozen:
            raise AppConfigurationFrozenError(
                "HTTP configuration is frozen. A server restart is required to "
                "change routes or mounts."
            )
        return app

    @staticmethod
    def _contains_path(prefix: str, path: str) -> bool:
        return path == prefix or path.startswith(prefix + "/")

    def _normalize_path(self, path: str) -> str:
        if (
            not path
            or not path.startswith("/")
            or "//" in path
            or any(char in path for char in "?#\\{}")
            or any(part in (".", "..") for part in path.split("/"))
        ):
            raise AppInvalidPathError(
                f"Invalid HTTP namespace {path!r}. Use an absolute literal path "
                "starting with '/' without query strings or path parameters."
            )
        path = path.rstrip("/")
        if not path:
            raise AppInvalidPathError("The root HTTP namespace '/' is reserved.")
        for reserved in ("/api", "/docs", "/redoc", "/openapi.json"):
            if self._contains_path(prefix=reserved, path=path):
                raise AppInvalidPathError(
                    f"HTTP namespace {path!r} is reserved for the framework. "
                    "Choose a plugin-specific namespace."
                )
        return path

    def _validate_namespace(self, registration: _HttpRegistration) -> None:
        for existing in self._registrations:
            if existing.owner_id != registration.owner_id and (
                self._contains_path(prefix=existing.prefix, path=registration.prefix)
                or self._contains_path(prefix=registration.prefix, path=existing.prefix)
            ):
                raise AppRegistrationConflictError(
                    f"HTTP namespace {registration.prefix!r} for "
                    f"{registration.owner_name} overlaps {existing.prefix!r} "
                    f"owned by {existing.owner_name}. "
                    "Choose separate plugin namespaces."
                )

    @staticmethod
    def _routes_for_registration(registration: _HttpRegistration) -> list[BaseRoute]:
        if registration.router is not None:
            staged = APIRouter(
                generate_unique_id_function=use_route_name_as_operation_id
            )
            staged.include_router(registration.router, prefix=registration.prefix)
            return list(staged.routes)
        return [Mount(registration.prefix, app=registration.asgi_app)]

    def _validate_routes(
        self,
        registrations: list[tuple[BaseRoute, str]],
        *,
        existing: list[tuple[BaseRoute, str]] | tuple[tuple[BaseRoute, str], ...] = (),
    ) -> None:
        methods: dict[tuple[str, str], str] = {}
        operation_ids: dict[str, str] = {}
        mounts: dict[str, str] = {}
        for top_route, owner_name in existing:
            for route in iter_route_contexts([top_route]):
                path = route.path
                if isinstance(route.original_route, Mount):
                    mounts.setdefault(path, owner_name)
                for method in route.methods or ():
                    methods.setdefault((method, path), owner_name)
                if isinstance(route.original_route, APIRoute):
                    operation_id = route.operation_id or route.unique_id
                    operation_ids.setdefault(operation_id, owner_name)
        for top_route, owner_name in registrations:
            for route in iter_route_contexts([top_route]):
                path = route.path
                if isinstance(route.original_route, Mount):
                    if path in mounts:
                        raise AppRegistrationConflictError(
                            f"Duplicate mount {path!r}: {mounts[path]} and {owner_name}."
                        )
                    mounts[path] = owner_name
                for method in route.methods or ():
                    key = (method, path)
                    if key in methods:
                        raise AppRegistrationConflictError(
                            f"Duplicate route {method} {path}: {methods[key]} and "
                            f"{owner_name}. Use distinct methods and paths."
                        )
                    methods[key] = owner_name
                if isinstance(route.original_route, APIRoute):
                    operation_id = route.operation_id or route.unique_id
                    if operation_id in operation_ids:
                        raise AppRegistrationConflictError(
                            f"Duplicate operation_id {operation_id!r}: "
                            f"{operation_ids[operation_id]} and {owner_name}. "
                            "Set distinct route names or explicit operation IDs."
                        )
                    operation_ids[operation_id] = owner_name

    def _collect_route_entries(
        self, app: FastAPI, registrations: list[_HttpRegistration]
    ) -> list[tuple[BaseRoute, str]]:
        entries: list[tuple[BaseRoute, str]] = [
            (route, "framework/application") for route in app.routes
        ]
        for registration in registrations:
            for route in self._routes_for_registration(registration=registration):
                entries.append((route, registration.owner_name))
        return entries

    def _validate_new_registration(
        self, app: FastAPI, registration: _HttpRegistration
    ) -> None:
        existing = self._collect_route_entries(
            app=app, registrations=self._registrations
        )
        new_entries = [
            (route, registration.owner_name)
            for route in self._routes_for_registration(registration=registration)
        ]
        self._validate_routes(registrations=new_entries, existing=existing)

    def _validate_registrations(
        self, app: FastAPI, registrations: list[_HttpRegistration]
    ) -> None:
        entries = self._collect_route_entries(app=app, registrations=registrations)
        self._validate_routes(registrations=entries)

    @log_and_propagate_error_on_service_method
    def include_router(
        self, router: APIRouter, *, owner: BasePlugin, prefix: str
    ) -> None:
        """Includes a plugin `APIRouter` on the server's FastAPI application.

        Routes included here always require Consortium authentication and are exposed
        in the parent OpenAPI schema (`/openapi.json`, `/docs`), affecting schema
        consumers such as `consortium_mcp`.

        Same-plugin nested prefixes are allowed; cross-plugin overlaps are refused.
        Routes and mounts are matched in registration order, so register specific
        routers before broader mounts under the same plugin namespace.

        Args:
            router: The configured FastAPI `APIRouter` to register.
            owner: The plugin instance registering this router.
            prefix: Absolute, literal, non-reserved URL prefix for all routes in the
                router.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `prefix` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `prefix`, routes, or operation IDs conflict.
        """
        app = self._get_configurable_app()
        prefix = self._normalize_path(path=prefix)
        registration = _HttpRegistration(owner=owner, prefix=prefix, router=router)
        self._validate_new_registration(app=app, registration=registration)
        self._validate_namespace(registration=registration)
        self._registrations.append(registration)
        self._logger.debug("Registered router at {!r} for plugin {}", prefix, owner)

    @log_and_propagate_error_on_service_method
    def mount(
        self,
        path: str,
        app: ASGIApp,
        *,
        owner: BasePlugin,
        auth: Literal["required", "public", "application"] = "required",
        lifespan: Lifespan | None = None,
    ) -> None:
        """Mounts an ASGI application on the server's FastAPI application.

        Mounted applications are isolated from the parent OpenAPI schema. Same-plugin
        nested mounts are allowed; cross-plugin overlaps are refused. Because routes
        and mounts are matched in registration order (and mount `auth` policies follow
        that order), register narrower protected mounts before broader or `"public"`
        mounts so the broader mount does not shadow them.

        Args:
            path: Absolute, literal, non-reserved mount path.
            app: Native ASGI application (for example `FastAPI`, `Starlette`,
                `StaticFiles`, or an MCP ASGI app).
            owner: The plugin instance registering this mount.
            auth: Authentication policy for HTTP requests under this mount:
                `"required"` enforces Consortium JWT auth (default), `"public"` skips
                Consortium auth, and `"application"` delegates auth to the mounted app.
            lifespan: Optional explicit ASGI lifespan context manager entered with `app`
                during server HTTP startup and exited in reverse registration order on
                shutdown.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppConfigurationFrozenError: If HTTP configuration is already frozen.
            AppInvalidPathError: If `path` is invalid or uses a reserved namespace.
            AppRegistrationConflictError: If `path` conflicts with another registration.
            AppServiceError: If `auth` is not a recognized policy value.
        """
        parent = self._get_configurable_app()
        path = self._normalize_path(path=path)
        if auth not in ("required", "public", "application"):
            raise AppServiceError(f"Unknown mount auth policy {auth!r} for {path!r}.")
        registration = _HttpRegistration(
            owner=owner,
            prefix=path,
            asgi_app=app,
            auth=auth,
            lifespan=lifespan,
        )
        self._validate_new_registration(app=parent, registration=registration)
        self._validate_namespace(registration=registration)
        self._registrations.append(registration)
        self._logger.debug(
            "Registered ASGI app mount at {!r} (auth={!r}) for plugin {}",
            path,
            auth,
            owner,
        )

    def has_registered_owner(self, plugin_id: str | uuid.UUID) -> bool:
        """Returns whether the given plugin has registered any HTTP routers or mounts.

        Args:
            plugin_id: The plugin's UUID or string UUID.

        Returns:
            `True` if at least one HTTP registration belongs to `plugin_id`.
        """
        owner_id = str(plugin_id)
        return any(
            registration.owner_id == owner_id for registration in self._registrations
        )

    def get_owner_for_path(self, path: str) -> BasePlugin | None:
        """Returns the plugin that owns the registered namespace containing `path`.

        Args:
            path: Request URL path to inspect.

        Returns:
            The owning `BasePlugin`, or `None` if `path` does not fall under any
            registered plugin namespace.
        """
        for registration in self._registrations:
            if self._contains_path(prefix=registration.prefix, path=path):
                return registration.owner
        return None

    def get_mount_auth_policy(
        self, scope: Scope
    ) -> Literal["required", "public", "application"] | None:
        """Resolves the mount authentication policy that applies to an ASGI `scope`.

        Mirrors Starlette's route dispatch order (including trailing-slash redirects)
        so authentication middleware enforces the policy of the mount that will
        actually handle the request.

        Args:
            scope: Incoming ASGI HTTP scope.

        Returns:
            The matched mount's auth policy (`"required"`, `"public"`, or
            `"application"`), or `None` if `scope` resolves to a non-mount route or no
            registered mount.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
        """
        app = self.get_app()
        selected = None
        partial = False
        for route in app.routes:
            match, _ = route.matches(scope)
            if match == Match.FULL:
                selected = route
                break
            if match == Match.PARTIAL:
                partial = True

        # Starlette only tries a slash redirect if no route matched, even partially.
        path = get_route_path(scope)
        if (
            selected is None
            and not partial
            and app.router.redirect_slashes
            and path != "/"
        ):
            redirect_scope = dict(scope)
            redirect_scope["path"] = (
                scope["path"].rstrip("/") if path.endswith("/") else scope["path"] + "/"
            )
            for route in app.routes:
                match, _ = route.matches(redirect_scope)
                if match != Match.NONE:
                    selected = route
                    break

        if isinstance(selected, Mount):
            for registration in self._registrations:
                if (
                    registration.prefix == selected.path
                    and registration.asgi_app is selected.app
                ):
                    return registration.auth
        return None

    def freeze(self) -> None:
        """Revalidates and attaches all buffered plugin HTTP registrations, then locks configuration.

        Registrations are applied to the FastAPI application in the order they were
        registered, and the cached OpenAPI schema is invalidated. Calling `freeze()`
        when already frozen is a no-op.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppRegistrationConflictError: If buffered registrations conflict with
                routes added directly to the FastAPI application before freezing.
        """
        app = self.get_app()
        if self._frozen:
            return
        self._validate_registrations(app=app, registrations=self._registrations)
        for registration in self._registrations:
            if registration.router is not None:
                app.include_router(registration.router, prefix=registration.prefix)
            elif registration.asgi_app is not None:
                app.mount(registration.prefix, registration.asgi_app)
        app.openapi_schema = None
        self._frozen = True

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncGenerator[None]:
        """Async context manager that enters and exits explicit mounted ASGI lifespans.

        Enters each mounted application's configured `lifespan` in registration order
        on startup and exits them in reverse order on shutdown.

        Args:
            app: The parent FastAPI application running this lifespan.

        Raises:
            AppLifecycleError: If any mounted application's lifespan raises during
                startup or teardown.
        """
        async with AsyncExitStack() as stack:
            try:
                for registration in self._registrations:
                    if (
                        registration.asgi_app is not None
                        and registration.lifespan is not None
                    ):
                        await stack.enter_async_context(
                            registration.lifespan(registration.asgi_app)
                        )
            except Exception as exc:
                raise AppLifecycleError(
                    f"Mounted HTTP application lifespan failed: {exc}"
                ) from exc
            yield

    def attach_app(self, app: FastAPI) -> None:
        """Binds a freshly prepared FastAPI application and resets per-run HTTP state.

        Args:
            app: The new FastAPI application instance for the server run.
        """
        self._app = app
        self._uvicorn_server = None
        self._frozen = False
        self._is_shutting_down = False
        self._registrations = []

    async def serve(self) -> None:
        """Runs Uvicorn against the frozen FastAPI application until shutdown.

        Raises:
            AppNotPreparedError: If no HTTP application has been attached.
            AppLifecycleError: If configuration is not frozen, or if Uvicorn fails to
                start.
        """
        server_config = self._server_config_service.server_config
        app = self.get_app()
        if not self._frozen:
            raise AppLifecycleError(
                "Freeze HTTP configuration before serving requests."
            )
        config = uvicorn.Config(
            app,
            host=server_config.local_host,
            port=server_config.local_port,
            log_level="error",
            server_header=False,
            headers=[("Server", server_config.server_header)]
            if server_config.server_header is not None
            else None,
            ssl_keyfile=server_config.ssl_keyfile,
            ssl_certfile=server_config.ssl_certfile,
            lifespan="on",
        )
        self._uvicorn_server = _UvicornServer(
            config=config,
            channels_service=self._channels_service,
        )

        async def serve_http() -> None:
            try:
                await self._uvicorn_server.serve()
            except (OSError, SystemExit) as exc:
                raise AppLifecycleError(f"HTTP server failed to start: {exc}") from exc

        serve_task = asyncio.create_task(serve_http())
        try:
            try:
                # Uvicorn does not run shutdown if its serving coroutine is cancelled.
                # Request a normal drain and lifespan exit before framework cleanup.
                await asyncio.shield(serve_task)
            except asyncio.CancelledError:
                self.request_shutdown()
                await serve_task
                raise
            if not self._uvicorn_server.started:
                raise AppLifecycleError(
                    "HTTP server startup failed. Check the server log."
                )
        finally:
            self._uvicorn_server = None

    @property
    def is_shutting_down(self) -> bool:
        """Whether the HTTP server is currently shutting down."""
        return self._is_shutting_down

    def mark_shutting_down(self) -> None:
        """Marks the HTTP server as shutting down so new requests receive HTTP 503."""
        self._is_shutting_down = True

    def request_shutdown(self) -> None:
        """Marks the server as shutting down and signals Uvicorn to exit gracefully."""
        self._is_shutting_down = True
        if self._uvicorn_server is not None:
            self._uvicorn_server.should_exit = True
