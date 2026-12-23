import asyncio
from collections.abc import AsyncGenerator, Iterable
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass
from typing import Literal

import uvicorn
from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.routing import APIRoute, iter_route_contexts
from loguru import logger
from starlette.routing import BaseRoute, Mount
from starlette.types import ASGIApp, Lifespan

from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppLifecycleError,
    AppNotPreparedError,
    AppRegistrationConflictError,
    AppServiceError,
)
from consortium.server.models.logging_models import LoggerType
from consortium.server.server_exception_handlers import (
    register_server_exception_handlers,
)
from consortium.server.services.server_config_service import ServerConfigService
from consortium.server.utils import (
    log_and_propagate_error_on_service_method,
    use_route_name_as_operation_id,
)


@dataclass(frozen=True)
class HttpRegistration:
    extension_label: str
    prefix: str
    # Serves every path under `prefix`.
    app: FastAPI
    auth: Literal["required", "public", "application"] = "required"
    mounted_app: ASGIApp | None = None
    lifespan: Lifespan | None = None


class AppService:
    """Manages the server's FastAPI application, extension HTTP registrations, and Uvicorn lifecycle.

    Extensions interact with this service through the label-bound
    `ExtensionAppService` facade (`self.services.extension_app_service`).
    Registrations made via `include_router()` and `mount()` are validated, and can be
    added until `freeze()`. Each is served by its own application, which receives every
    request under its prefix that no longer registered prefix contains.
    """

    def __init__(self, server_config_service: ServerConfigService) -> None:
        self._server_config_service = server_config_service
        self._is_shutting_down = False
        self._app: FastAPI | None = None
        self._uvicorn_server: uvicorn.Server | None = None
        self._frozen = False
        # Maps prefix -> registration.
        self._registrations: dict[str, HttpRegistration] = {}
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
                "during extension startup after the server prepares its app."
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
                    "Choose an extension-specific namespace."
                )
        return path

    def _validate_namespace(self, registration: HttpRegistration) -> None:
        duplicate = self._registrations.get(registration.prefix)
        if duplicate is not None:
            raise AppRegistrationConflictError(
                f"HTTP path {registration.prefix!r} for "
                f"{registration.extension_label!r} is already registered by "
                f"{duplicate.extension_label!r}. Use another path, or combine the "
                "routers into one."
            )
        for existing in self._registrations.values():
            if existing.extension_label != registration.extension_label and (
                self._contains_path(prefix=existing.prefix, path=registration.prefix)
                or self._contains_path(prefix=registration.prefix, path=existing.prefix)
            ):
                raise AppRegistrationConflictError(
                    f"HTTP namespace {registration.prefix!r} for "
                    f"{registration.extension_label!r} overlaps {existing.prefix!r} "
                    f"owned by {existing.extension_label!r}. "
                    "Choose separate extension namespaces."
                )

    # Each registration is served by a small app of its own, which formats errors like the
    # server's API.
    @staticmethod
    def _create_extension_app() -> FastAPI:
        app = FastAPI(
            openapi_url=None,
            generate_unique_id_function=use_route_name_as_operation_id,
        )
        register_server_exception_handlers(app=app)

        # Without this, Starlette answers an unhandled error with a plain text 500 before
        # the request log middleware can log it and answer with the standard error body.
        @app.exception_handler(Exception)
        async def propagate_unhandled_exception(
            request: Request, exc: Exception
        ) -> Response:
            raise exc

        return app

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
        self, app: FastAPI, registrations: Iterable[HttpRegistration]
    ) -> list[tuple[BaseRoute, str]]:
        entries: list[tuple[BaseRoute, str]] = [
            (route, "framework/application") for route in app.routes
        ]
        for registration in registrations:
            for route in registration.app.routes:
                entries.append((route, registration.extension_label))
        return entries

    def _validate_new_registration(
        self, app: FastAPI, registration: HttpRegistration
    ) -> None:
        existing = self._collect_route_entries(
            app=app, registrations=self._registrations.values()
        )
        new_entries = [
            (route, registration.extension_label) for route in registration.app.routes
        ]
        self._validate_routes(registrations=new_entries, existing=existing)

    def _validate_registrations(
        self, app: FastAPI, registrations: Iterable[HttpRegistration]
    ) -> None:
        entries = self._collect_route_entries(app=app, registrations=registrations)
        self._validate_routes(registrations=entries)

    @log_and_propagate_error_on_service_method
    def include_router(
        self, router: APIRouter, *, extension_label: str, prefix: str
    ) -> None:
        """Serves an extension's `APIRouter` under `prefix`.

        Routes included here always require Consortium authentication and are exposed
        in the server's OpenAPI schema (`/openapi.json`, `/docs`), affecting schema
        consumers such as `consortium_mcp`.

        Nested prefixes of one extension are allowed; overlaps between extensions, and
        the same prefix twice, are refused. A request goes to the longest registered
        prefix that contains its path, whatever the registration order.

        Args:
            router: The configured FastAPI `APIRouter` to register.
            extension_label: The label of the extension registering this router.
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
        extension_app = self._create_extension_app()
        extension_app.include_router(router, prefix=prefix)
        registration = HttpRegistration(
            extension_label=extension_label, prefix=prefix, app=extension_app
        )
        self._validate_namespace(registration=registration)
        self._validate_new_registration(app=app, registration=registration)
        self._registrations[prefix] = registration
        self._logger.debug(
            "Registered router at {!r} for extension {}", prefix, extension_label
        )

    @log_and_propagate_error_on_service_method
    def mount(
        self,
        path: str,
        app: ASGIApp,
        *,
        extension_label: str,
        auth: Literal["required", "public", "application"] = "required",
        lifespan: Lifespan | None = None,
    ) -> None:
        """Serves an ASGI application under `path`.

        Mounted applications are isolated from the server's OpenAPI schema. Nested
        mounts of one extension are allowed; overlaps between extensions, and the same
        path twice, are refused. A request goes to the longest registered path that
        contains its own, whatever the registration order, and gets that mount's `auth`
        policy.

        Args:
            path: Absolute, literal, non-reserved mount path.
            app: Native ASGI application (for example `FastAPI`, `Starlette`,
                `StaticFiles`, or an MCP ASGI app).
            extension_label: The label of the extension registering this mount.
            auth: Authentication policy for requests and websockets under this mount:
                `"required"` enforces Consortium auth (default), `"public"` skips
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
        extension_app = self._create_extension_app()
        extension_app.mount(path, app)
        registration = HttpRegistration(
            extension_label=extension_label,
            prefix=path,
            app=extension_app,
            auth=auth,
            mounted_app=app,
            lifespan=lifespan,
        )
        self._validate_namespace(registration=registration)
        self._validate_new_registration(app=parent, registration=registration)
        self._registrations[path] = registration
        self._logger.debug(
            "Registered ASGI app mount at {!r} (auth={!r}) for extension {}",
            path,
            auth,
            extension_label,
        )

    def has_registrations(self, extension_label: str) -> bool:
        """Returns whether an extension has registered any HTTP routers or mounts.

        Args:
            extension_label: The label of the extension.

        Returns:
            `True` if at least one HTTP registration belongs to `extension_label`.
        """
        return any(
            registration.extension_label == extension_label
            for registration in self._registrations.values()
        )

    def discard_registrations(self, extension_label: str) -> None:
        """Drops the routers and mounts of an extension that failed to load.

        Does nothing if it has none.

        Args:
            extension_label: The label of the extension.
        """
        self._registrations = {
            prefix: registration
            for prefix, registration in self._registrations.items()
            if registration.extension_label != extension_label
        }

    def get_registration_for_path(self, path: str) -> HttpRegistration | None:
        """Returns the registration that owns `path`: the longest registered prefix containing it.

        Args:
            path: Request URL path to look up.

        Returns:
            The owning registration, or `None` if no extension registered a prefix
            containing `path`.
        """
        while path:
            registration = self._registrations.get(path)
            if registration is not None:
                return registration
            path = path.rpartition("/")[0]
        return None

    def get_extension_routes(self) -> list[BaseRoute]:
        """Returns the routes of every registration, in registration order.

        Returns:
            The routes extensions registered, for building the OpenAPI schema.
        """
        return [
            route
            for registration in self._registrations.values()
            for route in registration.app.routes
        ]

    def freeze(self) -> None:
        """Revalidates all extension HTTP registrations, then locks configuration.

        The cached OpenAPI schema is invalidated. Calling `freeze()` when already frozen
        is a no-op.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
            AppRegistrationConflictError: If registrations conflict with routes added
                directly to the FastAPI application before freezing.
        """
        app = self.get_app()
        if self._frozen:
            return
        self._validate_registrations(
            app=app, registrations=self._registrations.values()
        )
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
                startup. An error it raises during teardown propagates unchanged.
        """
        async with AsyncExitStack() as stack:
            try:
                for registration in self._registrations.values():
                    if registration.lifespan is not None:
                        await stack.enter_async_context(
                            registration.lifespan(registration.mounted_app)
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
        self._registrations = {}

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
        self._uvicorn_server = uvicorn.Server(config)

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
