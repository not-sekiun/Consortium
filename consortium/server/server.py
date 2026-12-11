import asyncio

from fastapi import FastAPI
from loguru import logger
from pydantic import SecretStr
from starlette.middleware.base import BaseHTTPMiddleware

from consortium.api.models.enums import EventType, State
from consortium.framework._core.components import ComponentLifeCycle
from consortium.server.api import (
    agent_generators_api,
    agent_templates_api,
    agents_api,
    listener_templates_api,
    listeners_api,
    login_api,
    logout_api,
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
from consortium.server.models.logging_models import LoggerType
from consortium.server.objects.server_objects import ServerStatus
from consortium.server.server_exception_handlers import (
    register_server_exception_handlers,
)
from consortium.server.server_middleware import (
    check_if_plugin_is_running,
    check_if_remote_host_is_allowed,
    check_if_request_is_authenticated,
    check_if_server_is_shutting_down,
    log_rest_api_requests_and_responses,
)
from consortium.server.server_services import ServerServices
from consortium.server.utils import (
    get_container_networking_warnings,
    use_route_name_as_operation_id,
    wait_for_background_tasks,
)

# How long shutdown waits for the events already emitted to reach their handlers before
# it tears down the extensions that handle them.
_PENDING_EVENTS_TIMEOUT_SECONDS = 5.0
# How long shutdown waits for a listener, agent generator or plugin that is still
# starting to finish starting, so that it can be stopped.
_PENDING_START_TIMEOUT_SECONDS = 5.0


class Server:
    def __init__(
        self,
        services: ServerServices,
        in_memory_admin_username: str,
        in_memory_admin_password: SecretStr,
    ) -> None:
        # The account created on an in-memory database, which starts empty every time.
        self._services = services
        self._in_memory_admin_username = in_memory_admin_username
        self._in_memory_admin_password = in_memory_admin_password
        self._status = ServerStatus.STOPPED
        self._logger = logger.bind(
            logger_name="Server", logger_type=LoggerType.SERVER_LOGGER
        )

    def _prepare_app(self) -> FastAPI:
        app = FastAPI(
            lifespan=self._services.app_service.lifespan,
            generate_unique_id_function=use_route_name_as_operation_id,
        )
        app.state.services = self._services
        for module in (
            login_api,
            logout_api,
            server_api,
            users_api,
            user_accounts_api,
            roles_api,
            listener_templates_api,
            listeners_api,
            agent_templates_api,
            agent_generators_api,
            agents_api,
            tasks_api,
            websockets_api,
            assets_api,
            artifacts_api,
            payloads_api,
        ):
            app.include_router(module.router)
        for dispatch in (
            check_if_plugin_is_running,
            check_if_server_is_shutting_down,
            check_if_request_is_authenticated,
            check_if_remote_host_is_allowed,
            log_rest_api_requests_and_responses,
        ):
            app.add_middleware(BaseHTTPMiddleware, dispatch=dispatch)
        register_server_exception_handlers(app=app)
        original_openapi = app.openapi

        def customized_openapi():
            schema = original_openapi()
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
            await self._services.events_service.trigger_event(
                event_type=EventType.STOP_SERVER,
                message="Stopping server",
            )
        except Exception as exc:
            self._logger.opt(exception=exc).error("Failed to emit server stop event")

        # TODO: Add `timeout` to prevent hanging during shutdown. Do not replace
        #  `blocking` because we want non block (false, Any), block with finite timeout
        #  (true, float), block forever (true, None).
        self._logger.info("Stopping all running listeners...")
        # Gracefully stop all running listeners.
        for listener in self._services.listeners_service.get_all_listeners():
            await self._wait_for_pending_start(listener)
            if listener.status.state == State.RUNNING:
                try:
                    await self._services.listeners_service.stop_listener_by_listener_id(
                        listener_id=listener.listener_id,
                        blocking=True,
                    )
                    self._logger.success(
                        "- Stopped listener: {}.",
                        listener,
                    )
                except Exception as exc:
                    self._logger.error(
                        "- Failed to stop listener {} due to error: {}",
                        listener,
                        exc,
                    )
            else:
                self._logger.info(
                    "- Listener {} is not running, skipped stop procedure.",
                    listener,
                )

        # Gracefully stop all running agent generators.
        self._logger.info("Stopping all running agent generators...")
        for (
            agent_generator
        ) in self._services.agent_generators_service.get_all_agent_generators():
            await self._wait_for_pending_start(agent_generator)
            if agent_generator.status.state == State.RUNNING:
                try:
                    await self._services.agent_generators_service.stop_agent_generator_by_agent_generator_id(
                        agent_generator_id=agent_generator.agent_generator_id,
                        blocking=True,
                    )
                    self._logger.success(
                        "  - Stopped agent generator: {}.",
                        agent_generator,
                    )
                except Exception as exc:
                    self._logger.error(
                        "  - Failed to stop agent generator {} due to error: {}",
                        agent_generator,
                        exc,
                    )
            else:
                self._logger.info(
                    "  - Agent generator {} is not running, skipped stop procedure.",
                    agent_generator,
                )

        # Gracefully stop all running plugins.
        self._logger.info("Stopping all running plugins...")
        for plugin in self._services.plugins_service.get_all_plugins():
            await self._wait_for_pending_start(plugin)
            if plugin.status.state == State.RUNNING:
                try:
                    await self._services.plugins_service.stop_plugin_by_plugin_id(
                        plugin_id=plugin.plugin_id,
                        blocking=True,
                    )
                    self._logger.success(
                        "  - Stopped plugin: {}.",
                        plugin,
                    )
                except Exception as exc:
                    self._logger.error(
                        "  - Failed to stop plugin {} due to error: {}",
                        plugin,
                        exc,
                    )
            else:
                self._logger.info(
                    "  - Plugin {} is not running, skipped stop procedure.",
                    plugin,
                )

        # Tear down only after every plugin has stopped, so a running plugin never sees
        # another one torn down. Event hooks go last, so they still receive any event a
        # plugin emits while it stops or tears down. Most events are emitted in the
        # background, so each teardown first waits for the ones already emitted.
        abandoned_event_tasks: set[asyncio.Task] = set()
        await self._wait_for_pending_events(abandoned_event_tasks)
        self._logger.info("Tearing down all plugins...")
        for plugin in self._services.plugins_service.get_all_plugins():
            try:
                await plugin.on_teardown()
            except Exception as exc:
                self._logger.error(
                    "  - Failed to tear down plugin {} due to error: {}",
                    plugin,
                    exc,
                )

        await self._wait_for_pending_events(abandoned_event_tasks)
        # Unsubscribe every hook before any of them tears down, so no event, including
        # one emitted by a hook's own teardown, reaches a hook that is tearing down.
        events_service = self._services.events_service
        event_hooks = self._services.event_hooks_service.get_all_event_hooks()
        for event_hook in event_hooks:
            for (
                event_type
            ) in events_service.get_event_types_from_registered_event_handler(
                event_handler=event_hook.on_triggered,
            ):
                events_service.deregister_event_handler_from_event_type(
                    event_type=event_type,
                    event_handler=event_hook.on_triggered,
                )
        self._logger.info("Tearing down all event hooks...")
        for event_hook in event_hooks:
            try:
                await event_hook.on_teardown()
            except Exception as exc:
                self._logger.error(
                    "  - Failed to tear down event hook {} due to error: {}",
                    event_hook,
                    exc,
                )

        self._logger.info("Server shutdown complete")
        # Flush and complete the logger.
        await self._logger.complete()
        # Last, once nothing (including plugins) can still be using the database.
        try:
            await self._services.database_service.stop()
        except Exception as exc:
            self._logger.opt(exception=exc).error("Failed to stop the database")

        self._status = ServerStatus.STOPPED

    async def _wait_for_pending_start(self, component: ComponentLifeCycle) -> None:
        # A component that is still starting (its `on_started` is running, or its run
        # loop has not reached RUNNING yet) cannot be stopped. Wait for the start to
        # finish, so that it is stopped like any running component, but not forever: a
        # component whose start hangs is left as it is.
        if component.status.state is not State.STARTED:
            return
        try:
            async with asyncio.timeout(_PENDING_START_TIMEOUT_SECONDS):
                await component.wait_until_started()
        except TimeoutError:
            self._logger.warning(
                "- {} was still starting after {} seconds and is not stopped.",
                component,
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
        # A new in-memory database always holds the default roles, ADMIN included.
        admin_role = next(
            role
            for role in await self._services.authorization_service.get_all_roles()
            if role.name == "ADMIN"
        )
        await user_accounts_service.create_user_account(
            username=self._in_memory_admin_username,
            password=self._in_memory_admin_password.get_secret_value(),
            role_id=admin_role.role_id,
        )
        self._logger.warning(
            "The database is in memory: created user account '{}' with role ADMIN. "
            "Accounts and all other data are discarded when the server stops.",
            self._in_memory_admin_username,
        )

    async def _server_startup_procedure(self) -> None:
        if self._status == ServerStatus.RUNNING:
            return

        # Everything below, including plugins, may use the database.
        await self._services.database_service.start()
        await self._services.authorization_service.load_roles()
        await self._prepare_user_accounts()

        server_release = self._services.release_service.release
        server_config = self._services.server_config_service.server_config
        self._logger.info(
            f"Starting server (v{server_release.version} ({server_release.codename}) "
            f"released {server_release.datetime_released}) at "
            f"{server_config.local_host}:{server_config.local_port}...",
        )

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
        # Load listener and agent profiles.
        await (
            self._services.listener_profiles_service.load_framework_listener_profiles()
        )
        await self._services.agent_profiles_service.load_framework_agent_profiles()
        # Payloads, assets and artifacts repository services can load repository metadata
        # in any order as they do not depend on any other service. Payloads are
        # reconstructed lazily from their repository resources (each resource's `data`
        # field carries the payload metadata), so only the repository metadata needs
        # loading here.
        self._services.payloads_service.load_repository_metadata()
        self._services.assets_service.load_repository_metadata()
        self._services.artifacts_service.load_repository_metadata()
        await self._services.event_hooks_service.load_framework_event_hooks()
        # Load plugins last so that they can make use of other services during their
        # startup procedures.
        await self._services.plugins_service.load_framework_plugins()
        # Routes can only be changed while plugins set up and start. Freezing before the
        # start event means no start event handler can add a route, and a registration
        # conflict found while freezing aborts startup before the start is announced.
        self._services.app_service.freeze()
        # Trigger the server start event after all services have been started.
        await self._services.events_service.trigger_event(
            event_type=EventType.START_SERVER,
            message="Started server",
        )

    async def start_server(self) -> None:
        try:
            self._prepare_app()
            await self._server_startup_procedure()
            await self._services.app_service.serve()
        finally:
            await self._server_shutdown_procedure()
