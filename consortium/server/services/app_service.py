import asyncio
from collections.abc import AsyncGenerator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi.routing import APIRoute, iter_route_contexts
from loguru import logger
from starlette.routing import BaseRoute, Mount
from starlette.types import ASGIApp, Lifespan

from consortium.framework._core.logger_type import LoggerType
from consortium.framework.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppInvalidPathError,
    AppNotPreparedError,
    AppRegistrationConflictError,
    AppServiceError,
)
from consortium.server.server_exception_handlers import (
    register_server_exception_handlers,
)
from consortium.server.utils.error_utils import (
    log_and_propagate_error_on_service_method,
)
from consortium.server.utils.http_utils import use_route_name_as_operation_id

# How long the lifespan of a mount can take to start, and to exit.
_LIFESPAN_STARTUP_TIMEOUT_SECONDS = 60.0
_LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True)
class HttpRegistration:
    extension_label: str
    prefix: str
    # Serves every path under `prefix`.
    app: FastAPI
    # How many routes were checked for conflicts when it was registered. A router can still
    # gain routes after that.
    checked_route_count: int
    auth: Literal["required", "public", "application"] = "required"
    mounted_app: ASGIApp | None = None
    lifespan: Lifespan | None = None


class AppService:
    """Manages the server's FastAPI application and extension HTTP registrations.

    Extensions interact with this service through the label-bound
    `ExtensionAppService` facade (`self.services.extension_app_service`).
    Registrations made via `include_router()` and `mount()` are validated, and can be
    added until `freeze()`. Each is served by its own application, which receives every
    request under its prefix that no longer registered prefix contains.
    """

    def __init__(self) -> None:
        self._is_shutting_down = False
        self._app: FastAPI | None = None
        self._frozen = False
        # Maps prefix -> registration.
        self._registrations: dict[str, HttpRegistration] = {}
        # Maps the prefix of a mount to the state that its lifespan yielded.
        self._lifespan_states: dict[str, Mapping[str, Any]] = {}
        # The prefixes that cannot be served in this run. They stay registered, so their
        # requests are refused rather than passed on to a shorter prefix.
        self._failed_prefixes: set[str] = set()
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

    @staticmethod
    def _count_routes(app: FastAPI) -> int:
        return sum(1 for _ in iter_route_contexts(app.routes))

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
            extension_label=extension_label,
            prefix=prefix,
            app=extension_app,
            checked_route_count=self._count_routes(app=extension_app),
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
                shutdown. If it fails, only this mount becomes unavailable.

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
            checked_route_count=self._count_routes(app=extension_app),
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
        """Returns the routes of every available registration, in registration order.

        Returns:
            The routes extensions registered, for building the OpenAPI schema.
        """
        return [
            route
            for registration in self._registrations.values()
            if self.is_available(registration=registration)
            for route in registration.app.routes
        ]

    def get_lifespan_state(self, registration: HttpRegistration) -> Mapping[str, Any]:
        """Returns the state that the lifespan of a mount yielded, for `request.state`.

        Args:
            registration: The registration to return the state of.

        Returns:
            The state, empty if the registration has none.
        """
        return self._lifespan_states.get(registration.prefix, {})

    def is_available(self, registration: HttpRegistration) -> bool:
        """Returns whether a registration can be served.

        Args:
            registration: A registration of this server run.

        Returns:
            `False` if the registration was found to conflict with another one when HTTP
            configuration was frozen, or if its lifespan failed.
        """
        return registration.prefix not in self._failed_prefixes

    def freeze(self) -> None:
        """Locks HTTP configuration and rechecks all extension registrations.

        A registration that conflicts with another one by now, because its router gained
        routes after it was registered, is logged and becomes unavailable. The others
        are not affected. Calling `freeze()` when already frozen is a no-op.

        Raises:
            AppNotPreparedError: If the HTTP application has not been prepared yet.
        """
        app = self.get_app()
        if self._frozen:
            return
        checked: list[tuple[BaseRoute, str]] = [
            (route, "framework/application") for route in app.routes
        ]
        # The registrations that gained routes come last, so that a conflict they caused
        # is not blamed on another extension.
        for registration in sorted(
            self._registrations.values(),
            key=lambda registration: (
                self._count_routes(app=registration.app)
                != registration.checked_route_count
            ),
        ):
            routes = [
                (route, registration.extension_label)
                for route in registration.app.routes
            ]
            try:
                self._validate_routes(registrations=routes, existing=checked)
            except AppRegistrationConflictError as exc:
                self._failed_prefixes.add(registration.prefix)
                self._logger.error(
                    "The HTTP endpoints at {!r} of extension {} are unavailable: {}",
                    registration.prefix,
                    registration.extension_label,
                    exc,
                )
            else:
                checked.extend(routes)
        self._frozen = True

    @asynccontextmanager
    async def lifespan(self, app: FastAPI) -> AsyncGenerator[None]:
        """Async context manager that enters and exits explicit mounted ASGI lifespans.

        Enters each mounted application's configured `lifespan` in registration order
        on startup and exits them in reverse order on shutdown. One that fails, or does
        not start within 60 seconds, is logged and makes only its own mount unavailable.
        One that does not exit within 10 seconds is logged and cancelled.

        Args:
            app: The parent FastAPI application running this lifespan.
        """
        running: list[tuple[HttpRegistration, asyncio.Event, asyncio.Task]] = []
        try:
            for registration in self._registrations.values():
                if registration.lifespan is None:
                    continue
                entered, stop = asyncio.Event(), asyncio.Event()
                task = asyncio.create_task(
                    self._run_lifespan(
                        registration=registration,
                        lifespan=registration.lifespan,
                        entered=entered,
                        stop=stop,
                    )
                )
                running.append((registration, stop, task))
                try:
                    async with asyncio.timeout(_LIFESPAN_STARTUP_TIMEOUT_SECONDS):
                        await entered.wait()
                except TimeoutError:
                    self._logger.error(
                        "The HTTP mount at {!r} of extension {} is unavailable: its "
                        "lifespan did not start within {} seconds",
                        registration.prefix,
                        registration.extension_label,
                        _LIFESPAN_STARTUP_TIMEOUT_SECONDS,
                    )
                    self._failed_prefixes.add(registration.prefix)
                    task.cancel()
            yield
        finally:
            for registration, stop, task in reversed(running):
                stop.set()
                _, still_running = await asyncio.wait(
                    {task}, timeout=_LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS
                )
                if still_running:
                    self._logger.error(
                        "The lifespan of the HTTP mount at {!r} of extension {} did not "
                        "exit within {} seconds",
                        registration.prefix,
                        registration.extension_label,
                        _LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS,
                    )
                    # Bounded, as a lifespan can ignore its cancellation.
                    task.cancel()
                    await asyncio.wait(
                        {task}, timeout=_LIFESPAN_SHUTDOWN_TIMEOUT_SECONDS
                    )

    # Runs in a task of its own: a lifespan has to be exited by the task that entered it,
    # and one that is cancelled from the inside must not take the server with it.
    async def _run_lifespan(
        self,
        registration: HttpRegistration,
        lifespan: Lifespan,
        entered: asyncio.Event,
        stop: asyncio.Event,
    ) -> None:
        try:
            async with lifespan(registration.mounted_app) as state:
                self._lifespan_states[registration.prefix] = state or {}
                entered.set()
                await stop.wait()
        except Exception as exc:
            self._logger.opt(exception=exc).error(
                "The lifespan of the HTTP mount at {!r} of extension {} failed",
                registration.prefix,
                registration.extension_label,
            )
        finally:
            if not stop.is_set():
                self._failed_prefixes.add(registration.prefix)
            entered.set()

    def attach_app(self, app: FastAPI) -> None:
        """Binds a freshly prepared FastAPI application and resets per-run HTTP state.

        Args:
            app: The new FastAPI application instance for the server run.
        """
        self._app = app
        self._frozen = False
        self._is_shutting_down = False
        self._registrations = {}
        self._lifespan_states = {}
        self._failed_prefixes = set()

    @property
    def is_frozen(self) -> bool:
        """Whether HTTP configuration is locked, so no route can be added any more."""
        return self._frozen

    @property
    def is_shutting_down(self) -> bool:
        """Whether the HTTP server is currently shutting down."""
        return self._is_shutting_down

    def mark_shutting_down(self) -> None:
        """Marks the HTTP server as shutting down so new requests receive HTTP 503."""
        self._is_shutting_down = True
