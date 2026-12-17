import asyncio
import inspect
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import APIRouter
from pydantic import SecretStr

from consortium.api.models.enums import EventType, State
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.plugins import BasePlugin
from consortium.server import server as server_module
from consortium.server.exceptions.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppRegistrationConflictError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.utils import (
    run_async_background_task,
    wait_for_background_tasks,
)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def server(tmp_path):
    services = build_server_services(
        server_config=ServerConfigModel(local_host="127.0.0.1", local_port=0),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    server = Server(
        services=services,
        in_memory_admin_username="root",
        in_memory_admin_password=SecretStr("root-secret"),
    )
    server._prepare_app()
    return server, services


@pytest.mark.anyio
async def test_routes_are_frozen_before_the_server_start_event(server):
    server, services = server
    errors = []

    def add_route_on_start(event):
        try:
            services.app_service.include_router(
                APIRouter(), owner=MagicMock(), prefix="/late"
            )
        except AppConfigurationFrozenError as exc:
            errors.append(exc)

    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=add_route_on_start
    )
    try:
        await server._server_startup_procedure()
    finally:
        await server._server_shutdown_procedure()

    assert len(errors) == 1


@pytest.mark.anyio
async def test_a_route_conflict_aborts_startup_before_the_server_start_event(server):
    server, services = server
    started = []
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=started.append
    )
    router = APIRouter()
    router.add_api_route("/hello", lambda: None)
    services.app_service.include_router(router, owner=MagicMock(), prefix="/ui")
    # A route added straight onto the app after the plugin registered is only caught
    # when the routes are frozen.
    services.app_service.get_app().add_api_route("/ui/hello", lambda: None)

    try:
        with pytest.raises(AppRegistrationConflictError):
            await server._server_startup_procedure()
    finally:
        await server._server_shutdown_procedure()

    assert started == []


def _record_steps(monkeypatch, steps, targets):
    """Replaces each (object, method name, step) of `targets` with a stub that records its step."""
    for target, name, step in targets:
        monkeypatch.setattr(
            target,
            name,
            AsyncMock(side_effect=lambda *args, step=step, **kwargs: steps.append(step))
            if inspect.iscoroutinefunction(getattr(target, name))
            else MagicMock(
                side_effect=lambda *args, step=step, **kwargs: steps.append(step)
            ),
        )


def _startup_targets(services, server):
    return [
        (services.database_service, "start", "database"),
        (services.authorization_service, "load_roles", "roles"),
        (server, "_prepare_user_accounts", "accounts"),
        (services.payloads_service, "load_repository_metadata", "payloads"),
        (services.assets_service, "load_repository_metadata", "assets"),
        (services.artifacts_service, "load_repository_metadata", "artifacts"),
        (services.extensions_service, "load_framework_extensions", "extensions"),
        (services.app_service, "freeze", "freeze"),
    ]


@pytest.mark.anyio
async def test_startup_loads_the_extensions_after_the_repositories_and_before_the_routes_freeze(
    server, monkeypatch
):
    server, services = server
    steps = []
    _record_steps(monkeypatch, steps, _startup_targets(services, server))
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER,
        event_handler=lambda event: steps.append("start event"),
    )

    await server._server_startup_procedure()

    assert steps == [
        "database",
        "roles",
        "accounts",
        "payloads",
        "assets",
        "artifacts",
        "extensions",
        "freeze",
        "start event",
    ]


@pytest.mark.anyio
async def test_a_failure_that_aborts_loading_the_extensions_aborts_the_server_startup(
    server, monkeypatch
):
    # What makes the extensions service raise (a plugin that registered HTTP routes and
    # then failed to start, for example) is covered with the extensions service. Here it
    # is that the error reaches the caller, and the routes are not frozen and the start
    # of the server is not announced.
    server, services = server
    steps = []
    targets = [
        target
        for target in _startup_targets(services, server)
        if target[2] != "extensions"
    ]
    _record_steps(monkeypatch, steps, targets)
    monkeypatch.setattr(
        services.extensions_service,
        "load_framework_extensions",
        AsyncMock(side_effect=AppRegistrationConflictError("conflict")),
    )
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER,
        event_handler=lambda event: steps.append("start event"),
    )

    with pytest.raises(AppRegistrationConflictError):
        await server._server_startup_procedure()

    assert "freeze" not in steps
    assert "start event" not in steps


def test_only_the_server_can_load_and_unload_extensions(server):
    _, services = server

    assert services.extensions_service is not None
    assert not hasattr(
        services.to_extension_services(extension_label="acme.extension"),
        "extensions_service",
    )


def _fake_runnable(name, *, running=True):
    """A stand-in for a listener or agent generator that is running or stopped."""
    runnable = MagicMock(name=name)
    runnable.status.state = State.RUNNING if running else State.STOPPED
    return runnable


class _SteppedPlugin(BasePlugin):
    """A plugin that records its teardown in `steps` and can emit an event while it does."""

    label = "tests.server.stepped_plugin"
    name = "Stepped plugin"
    description = "Records its teardown."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    autostart = False

    def __init__(self, steps, emit_on_teardown=None):
        super().__init__()
        self._steps = steps
        self._emit_on_teardown = emit_on_teardown

    async def on_teardown(self):
        self._steps.append("teardown plugin")
        if self._emit_on_teardown is not None:
            self._emit_on_teardown()


class _SteppedEventHook(BaseEventHook):
    """An event hook that records the events it gets and its teardown in `steps`."""

    label = "tests.server.stepped_event_hook"
    name = "Stepped event hook"
    description = "Records what it gets."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    event_types = {EventType.LISTENER_STOPPED, EventType.LISTENER_REMOVED}

    def __init__(self, steps):
        super().__init__()
        self._steps = steps

    async def on_triggered(self, event):
        self._steps.append(f"event hook got {event.event_type}")

    async def on_teardown(self):
        self._steps.append("teardown event hook")


@pytest.mark.anyio
async def test_shutdown_stops_listeners_and_generators_then_the_extensions_then_the_database(
    server, monkeypatch
):
    server, services = server
    steps = []
    listener = _fake_runnable("listener")
    generator = _fake_runnable("generator")

    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.STOP_SERVER,
        event_handler=lambda event: steps.append("stop server event"),
    )
    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: [listener]
    )
    monkeypatch.setattr(
        services.listeners_service,
        "stop_listener_by_listener_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop listener")),
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "get_all_agent_generators",
        lambda: [generator],
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "stop_agent_generator_by_agent_generator_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop generator")),
    )
    shutdown_extensions = AsyncMock(
        side_effect=lambda **kwargs: steps.append("shut down extensions")
    )
    monkeypatch.setattr(
        services.extensions_service,
        "shutdown_framework_extensions",
        shutdown_extensions,
    )
    monkeypatch.setattr(
        services.database_service,
        "stop",
        AsyncMock(side_effect=lambda: steps.append("stop database")),
    )

    await server._server_shutdown_procedure()

    assert steps == [
        "stop server event",
        "stop listener",
        "stop generator",
        "shut down extensions",
        "stop database",
    ]
    # The extensions are given the wait for the events already emitted, to run before
    # each extension is torn down.
    shutdown_extensions.assert_awaited_once()
    await_args = shutdown_extensions.await_args
    assert await_args is not None
    assert callable(await_args.kwargs["before_teardown"])


@pytest.mark.anyio
async def test_events_emitted_during_shutdown_arrive_before_teardown(
    server, monkeypatch
):
    server, services = server
    events_service = services.events_service
    steps = []
    listener = _fake_runnable("listener")

    def emit_in_background(event_type):
        # As the real services do: events are emitted in the background.
        run_async_background_task(events_service.trigger_event(event_type=event_type))

    async def stop_listener(**kwargs):
        emit_in_background(EventType.LISTENER_STOPPED)

    plugin = _SteppedPlugin(
        steps, emit_on_teardown=lambda: emit_in_background(EventType.LISTENER_REMOVED)
    )
    event_hook = _SteppedEventHook(steps)
    await services.extensions_service.load_extension(
        loaded=plugin, kind=services.plugin_kind
    )
    await services.extensions_service.load_extension(
        loaded=event_hook, kind=services.event_hook_kind
    )
    events_service.register_event_handler_to_event_type(
        event_type=EventType.LISTENER_STOPPED,
        event_handler=lambda event: steps.append(f"plugin got {event.event_type}"),
    )
    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: [listener]
    )
    monkeypatch.setattr(
        services.listeners_service, "stop_listener_by_listener_id", stop_listener
    )

    await server._server_shutdown_procedure()

    # A stop event reaches the plugins before they tear down.
    assert steps.index(f"plugin got {EventType.LISTENER_STOPPED}") < steps.index(
        "teardown plugin"
    )
    # An event a plugin emits while it tears down reaches the event hooks before
    # they tear down.
    assert steps.index(f"event hook got {EventType.LISTENER_REMOVED}") < steps.index(
        "teardown event hook"
    )
    assert (
        events_service.get_event_types_from_registered_event_handler(
            event_handler=event_hook.on_triggered
        )
        == []
    )


@pytest.mark.anyio
async def test_a_hung_event_handler_delays_shutdown_once(server, monkeypatch):
    server, services = server
    monkeypatch.setattr(server_module, "_PENDING_EVENTS_TIMEOUT_SECONDS", 0.05)
    server._logger = MagicMock()
    server._logger.complete = AsyncMock()
    hang = asyncio.Event()

    async def hung_handler(event):
        await hang.wait()

    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.LISTENER_STOPPED, event_handler=hung_handler
    )
    run_async_background_task(
        services.events_service.trigger_event(event_type=EventType.LISTENER_STOPPED)
    )
    steps = []
    await services.extensions_service.load_extension(
        loaded=_SteppedPlugin(steps), kind=services.plugin_kind
    )
    await services.extensions_service.load_extension(
        loaded=_SteppedEventHook(steps), kind=services.event_hook_kind
    )

    try:
        await asyncio.wait_for(server._server_shutdown_procedure(), timeout=5)
    finally:
        hang.set()
        await wait_for_background_tasks(timeout=5)

    assert [step for step in steps if step.startswith("teardown")] == [
        "teardown plugin",
        "teardown event hook",
    ]
    # Given up on before the plugins tear down, and not waited for again before the
    # event hooks do.
    assert server._logger.warning.call_count == 1


class _ParkedPlugin(BasePlugin):
    label = "tests.server.parked_plugin"
    name = "Parked plugin"
    description = "Runs until it is stopped."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    autostart = False

    async def on_running(self):
        await self.stop_event.wait()


@pytest.mark.anyio
async def test_shutdown_stops_a_plugin_whose_run_loop_has_not_begun(server):
    server, services = server
    plugin = _ParkedPlugin()
    await services.extensions_service.load_extension(
        loaded=plugin, kind=services.plugin_kind
    )
    # `start` returns as soon as the run loop is scheduled, before it reaches RUNNING.
    await plugin.start()
    assert plugin.status.state == State.STARTED

    await server._server_shutdown_procedure()

    assert plugin.status.state == State.STOPPED


def _starting_runnable(name, steps):
    """A stand-in that is still starting, and reaches RUNNING once its start is waited for."""
    runnable = MagicMock(name=name)
    runnable.status.state = State.STARTED

    async def wait_until_started():
        steps.append(f"wait {name}")
        runnable.status.state = State.RUNNING

    runnable.wait_until_started = wait_until_started
    return runnable


@pytest.mark.anyio
async def test_shutdown_waits_for_every_starting_listener_and_generator_then_stops_it(
    server, monkeypatch
):
    server, services = server
    steps = []
    listener = _starting_runnable("listener", steps)
    generator = _starting_runnable("generator", steps)
    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: [listener]
    )
    monkeypatch.setattr(
        services.listeners_service,
        "stop_listener_by_listener_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop listener")),
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "get_all_agent_generators",
        lambda: [generator],
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "stop_agent_generator_by_agent_generator_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop generator")),
    )

    await server._server_shutdown_procedure()

    assert steps == [
        "wait listener",
        "stop listener",
        "wait generator",
        "stop generator",
    ]


@pytest.mark.anyio
async def test_a_start_that_hangs_does_not_stall_shutdown(server, monkeypatch):
    server, services = server
    monkeypatch.setattr(server_module, "_PENDING_START_TIMEOUT_SECONDS", 0.05)
    release = asyncio.Event()

    class _HangingPlugin(_ParkedPlugin):
        label = "tests.server.hanging_plugin"

        async def on_started(self):
            await release.wait()

    plugin = _HangingPlugin()
    await services.extensions_service.load_extension(
        loaded=plugin, kind=services.plugin_kind
    )
    start = asyncio.create_task(plugin.start())
    await asyncio.sleep(0)
    assert plugin.status.state == State.STARTED
    warnings = []
    sink_id = server_module.logger.add(
        lambda message: warnings.append(str(message)), level="WARNING"
    )
    try:
        async with asyncio.timeout(5):
            await server._server_shutdown_procedure()
    finally:
        server_module.logger.remove(sink_id)
        release.set()
        await start
        await plugin.wait_until_started()
        await plugin.stop()

    assert any("was still starting after 0.05 seconds" in w for w in warnings)
