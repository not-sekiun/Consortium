import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.openapi.utils import get_openapi
from loguru import logger
from starlette.middleware.base import BaseHTTPMiddleware

from consortium.api.models.enums import EventType, State
from consortium.framework._core.logger_type import LoggerType
from consortium.framework._core.runnables import RunnableLifeCycle
from consortium.framework.service_exceptions.app_service_exceptions import (
    AppLifecycleError,
)
from consortium.server.api import (
    agent_generators_api,
    agent_templates_api,
    agents_api,
    listener_templates_api,
    listeners_api,
    login_api,
    logout_api,
    remote_providers_api,
    roles_api,
    server_api,
    tasks_api,
    user_accounts_api,
    users_api,
    websockets_api,
)
from consortium.server.api.repository_apis import (
    artifacts_api,
    assets_api,
    payloads_api,
)
from consortium.server.objects.server_objects import ServerStatus
from consortium.server.server_exception_handlers import (
    register_server_exception_handlers,
)
from consortium.server.server_middleware import (
    ExtensionDispatcher,
    RemoteHostMiddleware,
    RequestLogMiddleware,
    check_if_request_is_authenticated,
    check_if_server_is_shutting_down,
    check_request_body_size,
)
from consortium.server.server_services import ServerServices
from consortium.server.utils.background_task_utils import (
    TaskInterruptedError,
    run_with_time_limit,
    wait_for_background_tasks,
)
from consortium.server.utils.environment_utils import get_container_networking_warnings
from consortium.server.utils.http_utils import use_route_name_as_operation_id

if TYPE_CHECKING:
    import grpc

# How long shutdown waits for the events already emitted to reach their handlers before
# it tears down the extensions that handle them.
_PENDING_EVENTS_TIMEOUT_SECONDS = 5.0
# How long shutdown waits for a listener or agent generator that is still starting to
# finish starting, so that it can be stopped. It is also what the extensions service is
# given for its plugins, for loads and unloads still under way, and for an event hook's
# running handlers to finish before it tears down.
_PENDING_START_TIMEOUT_SECONDS = 5.0
# How long shutdown lets the requests and websockets that are still open finish before it
# cancels them.
_OPEN_REQUESTS_TIMEOUT_SECONDS = 5
# How long shutdown gives the handlers of the server stop event, which is when extensions
# save their state, and each listener and agent generator to stop, and to end once it is
# cancelled for not stopping. The unfinished tasks get it once, all together.
_STOP_TIMEOUT_SECONDS = 10.0


class Server:
    def __init__(self, services: ServerServices) -> None:
        self._services = services
        self._status = ServerStatus.STOPPED
        # None unless the config enables gRPC.
        self._grpc_server: grpc.aio.Server | None = None
        self._logger = logger.bind(
            logger_name="Server", logger_type=LoggerType.SERVER_LOGGER
        )

    def _prepare_app(self) -> FastAPI:
        app = FastAPI(
            lifespan=self._services.app_service.lifespan,
            generate_unique_id_function=use_route_name_as_operation_id,
        )
        app.state.services = self._services
        app.include_router(login_api.router)
        app.include_router(logout_api.router)
        app.include_router(server_api.router)
        app.include_router(users_api.router)
        app.include_router(user_accounts_api.router)
        app.include_router(roles_api.router)
        app.include_router(listener_templates_api.router)
        app.include_router(listeners_api.router)
        app.include_router(agent_templates_api.router)
        app.include_router(agent_generators_api.router)
        app.include_router(remote_providers_api.router)
        app.include_router(agents_api.router)
        app.include_router(tasks_api.router)
        app.include_router(websockets_api.router)
        app.include_router(assets_api.router)
        app.include_router(artifacts_api.router)
        app.include_router(payloads_api.router)
        # The last middleware added is the first to see a request.
        app.add_middleware(
            BaseHTTPMiddleware, dispatch=check_if_server_is_shutting_down
        )
        app.add_middleware(BaseHTTPMiddleware, dispatch=check_request_body_size)
        app.add_middleware(
            BaseHTTPMiddleware, dispatch=check_if_request_is_authenticated
        )
        app.add_middleware(ExtensionDispatcher)
        app.add_middleware(RemoteHostMiddleware)
        app.add_middleware(RequestLogMiddleware)
        register_server_exception_handlers(app=app)

        # A session that ends after the middleware checked it is refused by a dependency.
        # The response is empty, like the middleware's own. Not registered with the
        # handlers above because the apps of extensions share those.
        @app.exception_handler(401)
        async def unauthorized_exception_handler(
            request: Request, exc: HTTPException
        ) -> Response:
            return Response(status_code=401)

        def customized_openapi():
            if app.openapi_schema is not None:
                return app.openapi_schema
            schema = get_openapi(
                title=app.title,
                version=app.version,
                routes=[
                    *app.routes,
                    *self._services.app_service.get_extension_routes(),
                ],
            )
            schema.get("paths", {}).get("/api/login", {}).get("post", {}).get(
                "responses", {}
            ).pop("422", None)
            for name, model in schema.get("components", {}).get("schemas", {}).items():
                if "ErrorModel" not in name:
                    continue
                for example in model.get("examples", []):
                    error = example.get("error")
                    if isinstance(error, dict):
                        detail = error.pop("detail", None)
                        error["detail"] = detail
            # Extensions can still register routes until then.
            if self._services.app_service.is_frozen:
                app.openapi_schema = schema
            return schema

        app.openapi = customized_openapi
        self._services.app_service.attach_app(app=app)
        return app

    async def _server_shutdown_procedure(self) -> None:
        if self._status == ServerStatus.SHUTTING_DOWN:
            return

        self._logger.info("Shutting down server...")
        self._status = ServerStatus.SHUTTING_DOWN
        self._services.app_service.mark_shutting_down()

        # Signal to event hooks that the server is stopping first.
        try:
            await run_with_time_limit(
                coroutine=self._services.events_service.trigger_event(
                    event_type=EventType.STOP_SERVER,
                    message="Stopping server",
                ),
                timeout=_STOP_TIMEOUT_SECONDS,
            )
        except TaskInterruptedError:
            self._logger.warning(
                "The server stop event was still being handled after {} seconds. "
                "Shutdown goes on without waiting for it.",
                _STOP_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            self._logger.opt(exception=exc).error("Failed to emit server stop event")

        self._logger.info("Stopping all running listeners...")
        for listener in self._services.listeners_service.get_all_listeners():
            await self._stop_or_cancel(
                runnable=listener,
                stop=functools.partial(
                    self._services.listeners_service.stop_listener_by_listener_id,
                    listener_id=listener.listener_id,
                ),
                cancel=functools.partial(
                    self._services.listeners_service.cancel_listener_by_listener_id,
                    listener_id=listener.listener_id,
                ),
            )

        self._logger.info("Stopping all running agent generators...")
        for (
            agent_generator
        ) in self._services.agent_generators_service.get_all_agent_generators():
            await self._stop_or_cancel(
                runnable=agent_generator,
                stop=functools.partial(
                    self._services.agent_generators_service.stop_agent_generator_by_agent_generator_id,
                    agent_generator_id=agent_generator.agent_generator_id,
                ),
                cancel=functools.partial(
                    self._services.agent_generators_service.cancel_agent_generator_by_agent_generator_id,
                    agent_generator_id=agent_generator.agent_generator_id,
                ),
            )

        # Only now, because stopping a remote listener or build needs its provider.
        # Without a grace period: the connections of providers do not end by themselves.
        if self._grpc_server is not None:
            await self._grpc_server.stop(grace=None)

        # Before the extensions, which a capability can use, and while event hooks can
        # still be told how the tasks ended.
        self._logger.info("Stopping all unfinished tasks...")
        await self._services.task_execution_service.stop_all_tasks(
            timeout=_STOP_TIMEOUT_SECONDS
        )

        # Stop and tear down every extension: every plugin is stopped first, so a
        # running plugin never sees another one torn down, then every extension is torn
        # down, never before one that depends on it, whatever their kinds, and otherwise
        # plugins before event hooks, so an event hook still receives the events plugins
        # emit while they tear down. Most events are emitted in the background, so
        # before each extension is torn down the events already emitted are waited for.
        abandoned_event_tasks: set[asyncio.Task] = set()
        await self._services.extensions_service.shutdown_framework_extensions(
            timeout=_PENDING_START_TIMEOUT_SECONDS,
            before_teardown=lambda: self._wait_for_pending_events(
                abandoned_event_tasks
            ),
        )

        # Drain any tasks submitted while plugins were stopping or tearing down, and
        # their completion announcements, before closing the database.
        await self._services.task_execution_service.stop_all_tasks(
            timeout=_PENDING_EVENTS_TIMEOUT_SECONDS
        )
        await self._wait_for_pending_events(abandoned_event_tasks)

        self._logger.info("Server shutdown complete")
        # Flush and complete the logger.
        await self._logger.complete()
        # Last, once nothing (including plugins) can still be using the database.
        try:
            await self._services.database_service.stop()
        except Exception as exc:
            self._logger.opt(exception=exc).error("Failed to stop the database")

        self._status = ServerStatus.STOPPED

    # Stops a listener or an agent generator. One that refuses to stop or does not stop in
    # time is cancelled, as the extensions service does with plugins, so that it does not go
    # on while the extensions it uses are torn down.
    async def _stop_or_cancel(
        self,
        runnable: RunnableLifeCycle,
        stop: Callable[[], Awaitable[object]],
        cancel: Callable[[], Awaitable[object]],
    ) -> None:
        await self._wait_for_pending_start(runnable)
        # One stopped just before shutdown can still be finishing its run.
        if (
            runnable.status.state != State.RUNNING
            and runnable._runtime_loop_task is None
        ):
            self._logger.info("- {} is not running, skipped stop procedure.", runnable)
            return

        async def stop_and_wait() -> None:
            if runnable.status.state == State.RUNNING:
                await stop()
            await runnable.wait_until_stopped()

        async def cancel_and_wait() -> None:
            if runnable.status.state == State.RUNNING:
                # Its stop timed out in, or was refused by, `on_stopped`.
                await cancel()
                self._logger.warning("- Cancelled: {}.", runnable)
            elif (
                runnable.status.state == State.STOPPING
                and runnable._runtime_loop_task is not None
            ):
                # Its `on_stopped` ignored its cancellation, so its stop never ends and
                # holds the lock that `cancel` needs.
                runnable._runtime_loop_task.cancel()
                await runnable.wait_until_stopped()
                self._logger.warning(
                    "- Cancelled the run of {}, whose stop did not end.", runnable
                )
            elif await runnable._cancel_run_still_draining():
                # Its stop was committed, or went FATAL, but its run went on.
                self._logger.warning(
                    "- Cancelled the run of {}, which went on after it was stopped.",
                    runnable,
                )

        try:
            await run_with_time_limit(
                coroutine=stop_and_wait(), timeout=_STOP_TIMEOUT_SECONDS
            )
            self._logger.success("- Stopped: {}.", runnable)
            return
        except TaskInterruptedError:
            self._logger.warning(
                "- {} did not stop within {} seconds.", runnable, _STOP_TIMEOUT_SECONDS
            )
        except Exception as exc:
            self._logger.error("- Failed to stop {} due to error: {}", runnable, exc)
        try:
            await run_with_time_limit(
                coroutine=cancel_and_wait(), timeout=_STOP_TIMEOUT_SECONDS
            )
        except TaskInterruptedError:
            self._logger.error(
                "- {} was still running {} seconds after it was cancelled.",
                runnable,
                _STOP_TIMEOUT_SECONDS,
            )
        except Exception as exc:
            self._logger.error("- Failed to cancel {} due to error: {}", runnable, exc)

    async def _wait_for_pending_start(self, runnable: RunnableLifeCycle) -> None:
        # A runnable that is still starting (its `on_started` is running, or its run
        # loop has not reached RUNNING yet) cannot be stopped. Wait for the start to
        # finish, so that it is stopped like any running runnable, but not forever: a
        # start that hangs is cancelled.
        if runnable.status.state is not State.STARTED:
            return
        try:
            async with asyncio.timeout(_PENDING_START_TIMEOUT_SECONDS):
                await runnable.wait_until_started()
            return
        except TimeoutError:
            self._logger.warning(
                "- {} was still starting after {} seconds. Cancelling its start.",
                runnable,
                _PENDING_START_TIMEOUT_SECONDS,
            )
        try:
            async with asyncio.timeout(_PENDING_START_TIMEOUT_SECONDS):
                await runnable._cancel_pending_start()
        except TimeoutError:
            self._logger.error(
                "- {} was still starting {} seconds after its start was cancelled.",
                runnable,
                _PENDING_START_TIMEOUT_SECONDS,
            )

    async def _wait_for_pending_events(
        self, abandoned_event_tasks: set[asyncio.Task]
    ) -> None:
        # Tasks an earlier wait gave up on are not waited for again, so one stuck event
        # handler delays shutdown only once.
        still_running = await wait_for_background_tasks(
            timeout=_PENDING_EVENTS_TIMEOUT_SECONDS, ignore=abandoned_event_tasks
        )
        if still_running:
            abandoned_event_tasks.update(still_running)
            self._logger.warning(
                "{} event(s) emitted during shutdown were still being handled after {} "
                "seconds. Shutdown goes on without them.",
                len(still_running),
                _PENDING_EVENTS_TIMEOUT_SECONDS,
            )

    async def _prepare_user_accounts(self) -> None:
        user_accounts_service = self._services.user_accounts_service
        if not self._services.database_service.is_in_memory:
            if not await user_accounts_service.get_all_user_accounts():
                self._logger.warning(
                    "No user accounts exist, so nobody can log in. Create one with "
                    "`consortium account create <username> --role ADMIN`."
                )
            return
        in_memory_admin = (
            self._services.server_config_service.server_config.database.in_memory_admin
        )
        # A new in-memory database always holds the default roles, ADMIN included.
        admin_role = next(
            role
            for role in await self._services.authorization_service.get_all_roles()
            if role.name == "ADMIN"
        )
        await user_accounts_service.create_user_account(
            username=in_memory_admin.username,
            password=in_memory_admin.password.get_secret_value(),
            role_id=admin_role.role_id,
        )
        self._logger.warning(
            "The database is in memory: created user account '{}' with role ADMIN. "
            "Accounts and all other data are discarded when the server stops.",
            in_memory_admin.username,
        )

    async def _server_startup_procedure(self) -> None:
        if self._status == ServerStatus.RUNNING:
            return

        server_release = self._services.release_service.release
        server_config = self._services.server_config_service.server_config
        self._logger.info(
            f"Starting server (v{server_release.version} ({server_release.codename}) "
            f"released {server_release.datetime_released}) at "
            f"{server_config.local_host}:{server_config.local_port}...",
        )

        # Everything below, including plugins, may use the database.
        await self._services.database_service.start()
        await self._services.authorization_service.load_roles()
        await self._prepare_user_accounts()
        # Recover any tasks left QUEUED or RUNNING by a previous server lifetime
        # before extensions load or clients connect, since their owning agents and
        # in-memory runtimes no longer exist.
        await self._services.tasks_service.recover_interrupted_tasks()

        # Report container networking misconfigurations up front. The server would
        # otherwise start, pass its health check, and be silently unreachable from
        # outside its own container.
        for warning in await get_container_networking_warnings(
            local_host=server_config.local_host,
            local_port=server_config.local_port,
        ):
            self._logger.warning(warning)

        self._status = ServerStatus.RUNNING

        # Setup all services and emit startup event.
        # Payloads, assets and artifacts repository services can load repository metadata
        # in any order as they do not depend on any other service. Payloads are
        # reconstructed lazily from their repository resources (each resource's `data`
        # field carries the payload metadata), so only the repository metadata needs
        # loading here.
        await self._services.payloads_service.load_repository_metadata()
        await self._services.assets_service.load_repository_metadata()
        await self._services.artifacts_service.load_repository_metadata()
        # Load every extension in one dependency order across all kinds. Independent
        # extensions load in the order of the kinds (listener templates, agent handlers,
        # agent templates, event hooks, plugins), so plugins load last and can use the other
        # services, and the extensions they use, during their startup procedures.
        await self._services.extensions_service.load_framework_extensions(
            disabled_types=server_config.disabled_extension_types
        )
        # Routes can only be changed while extensions load.
        self._services.app_service.freeze()

    # Whether what the config asks for can be served, so that a taken port or a missing
    # package is reported before anything loads.
    async def _can_serve(self) -> bool:
        server_config = self._services.server_config_service.server_config
        if not await self._is_port_available(
            host=server_config.local_host, port=server_config.local_port
        ):
            return False
        if not server_config.grpc.enabled:
            return True
        try:
            import grpc  # noqa: F401
        except ImportError:
            self._logger.error(
                "Failed to start server. `server.grpc` is enabled, but gRPC is not "
                "installed. Install it with `uv sync --all-packages --extra grpc`."
            )
            return False
        return await self._is_port_available(
            host=server_config.grpc.local_host, port=server_config.grpc.local_port
        )

    # Binds the address and lets it go again.
    async def _is_port_available(self, host: str, port: int) -> bool:
        try:
            probe = await asyncio.get_running_loop().create_server(
                asyncio.Protocol, host=host, port=port, start_serving=False
            )
        except OSError as exc:
            self._logger.error(
                "Failed to start server. Cannot listen on {}:{}: {}. Check that no other "
                "process is already using that address.",
                host,
                port,
                exc,
            )
            return False
        probe.close()
        return True

    async def _start_grpc_server(self) -> None:
        grpc_config = self._services.server_config_service.server_config.grpc
        if not grpc_config.enabled:
            return
        # Imported here: gRPC is an optional dependency.
        from consortium.server.grpc.grpc_server import start_grpc_server

        self._grpc_server = await start_grpc_server(
            grpc_config=grpc_config,
            remote_providers_service=self._services.remote_providers_service,
        )
        self._logger.info(
            "Remote providers can connect at {}:{}",
            grpc_config.local_host,
            grpc_config.local_port,
        )

    # Serves until the process is signalled to stop or the caller is cancelled.
    async def _serve(self, app: FastAPI) -> None:
        server_config = self._services.server_config_service.server_config
        uvicorn_server = uvicorn.Server(
            uvicorn.Config(
                app,
                host=server_config.local_host,
                port=server_config.local_port,
                log_level="error",
                server_header=False,
                headers=[("Server", server_config.server_header)]
                if server_config.server_header is not None
                else None,
                ssl_keyfile=server_config.ssl.keyfile,
                ssl_certfile=server_config.ssl.certfile,
                lifespan="on",
                timeout_graceful_shutdown=_OPEN_REQUESTS_TIMEOUT_SECONDS,
            )
        )

        async def run_uvicorn() -> None:
            try:
                await uvicorn_server.serve()
            except (OSError, SystemExit) as exc:
                raise AppLifecycleError(f"HTTP server failed to start: {exc}") from exc

        # Runs alongside serving, so that a slow handler of the event does not keep the
        # server from stopping.
        async def announce_start() -> None:
            while not uvicorn_server.started:
                await asyncio.sleep(0.05)
            try:
                await self._services.events_service.trigger_event(
                    event_type=EventType.START_SERVER,
                    message="Started server",
                )
            except Exception as exc:
                self._logger.opt(exception=exc).error(
                    "Failed to emit server start event"
                )

        serve_task = asyncio.create_task(run_uvicorn())
        announcement = asyncio.create_task(announce_start())
        try:
            # Uvicorn does not run shutdown if its serving coroutine is cancelled.
            # Request a normal drain and lifespan exit before framework cleanup.
            await asyncio.shield(serve_task)
        except asyncio.CancelledError:
            uvicorn_server.should_exit = True
            await serve_task
            raise
        finally:
            announcement.cancel()
            # A handler of the start event can ignore its cancellation.
            await asyncio.wait({announcement}, timeout=_STOP_TIMEOUT_SECONDS)

    async def start_server(self) -> None:
        if not await self._can_serve():
            return
        try:
            app = self._prepare_app()
            await self._server_startup_procedure()
            # After the agent handlers have loaded, which remote templates need.
            await self._start_grpc_server()
            await self._serve(app=app)
        finally:
            await self._server_shutdown_procedure()
