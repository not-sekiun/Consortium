import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import APIRouter
from pydantic import SecretStr

from consortium.api.models.enums import EventType, State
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


def _fake_extension(name, steps, *, running=True):
    """A stand-in for a listener, generator, plugin or event hook that records its teardown."""
    extension = MagicMock(name=name)
    extension.status.state = State.RUNNING if running else State.STOPPED
    extension.on_teardown = AsyncMock(
        side_effect=lambda: steps.append(f"teardown {name}")
    )
    return extension


@pytest.mark.anyio
async def test_shutdown_stops_everything_before_tearing_down(server, monkeypatch):
    server, services = server
    steps = []
    listener = _fake_extension("listener", steps)
    generator = _fake_extension("generator", steps)
    plugin_a = _fake_extension("plugin a", steps)
    plugin_b = _fake_extension("plugin b", steps)
    event_hook = _fake_extension("event hook", steps)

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
    monkeypatch.setattr(
        services.plugins_service, "get_all_plugins", lambda: [plugin_a, plugin_b]
    )
    monkeypatch.setattr(
        services.plugins_service,
        "stop_plugin_by_plugin_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop plugin")),
    )
    monkeypatch.setattr(
        services.event_hooks_service, "get_all_event_hooks", lambda: [event_hook]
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
        "stop plugin",
        "stop plugin",
        "teardown plugin a",
        "teardown plugin b",
        "teardown event hook",
        "stop database",
    ]


@pytest.mark.anyio
async def test_a_failing_teardown_does_not_stop_the_rest(server, monkeypatch):
    server, services = server
    steps = []
    failing_plugin = _fake_extension("failing plugin", steps, running=False)
    failing_plugin.on_teardown = AsyncMock(side_effect=RuntimeError("boom"))
    failing_event_hook = _fake_extension("failing event hook", steps)
    failing_event_hook.on_teardown = AsyncMock(side_effect=RuntimeError("boom"))
    plugin = _fake_extension("plugin", steps, running=False)
    event_hook = _fake_extension("event hook", steps)
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.LISTENER_STOPPED,
        event_handler=failing_event_hook.on_triggered,
    )

    monkeypatch.setattr(
        services.plugins_service,
        "get_all_plugins",
        lambda: [failing_plugin, plugin],
    )
    monkeypatch.setattr(
        services.event_hooks_service,
        "get_all_event_hooks",
        lambda: [failing_event_hook, event_hook],
    )
    monkeypatch.setattr(
        services.database_service,
        "stop",
        AsyncMock(side_effect=lambda: steps.append("stop database")),
    )

    await server._server_shutdown_procedure()

    failing_plugin.on_teardown.assert_awaited_once()
    failing_event_hook.on_teardown.assert_awaited_once()
    assert steps == ["teardown plugin", "teardown event hook", "stop database"]
    assert (
        services.events_service.get_event_types_from_registered_event_handler(
            event_handler=failing_event_hook.on_triggered
        )
        == []
    )


@pytest.mark.anyio
async def test_events_emitted_during_shutdown_arrive_before_teardown(
    server, monkeypatch
):
    server, services = server
    events_service = services.events_service
    steps = []
    listener = _fake_extension("listener", steps)
    plugin = _fake_extension("plugin", steps, running=False)
    event_hook = _fake_extension("event hook", steps)

    def emit_in_background(event_type):
        # As the real services do: events are emitted in the background.
        run_async_background_task(events_service.trigger_event(event_type=event_type))

    async def stop_listener(**kwargs):
        emit_in_background(EventType.LISTENER_STOPPED)

    async def tear_down_plugin():
        steps.append("teardown plugin")
        emit_in_background(EventType.LISTENER_REMOVED)

    plugin.on_teardown = AsyncMock(side_effect=tear_down_plugin)
    event_hook.on_triggered = AsyncMock(
        side_effect=lambda event: steps.append(f"event hook got {event.event_type}")
    )
    events_service.register_event_handler_to_event_type(
        event_type=EventType.LISTENER_STOPPED,
        event_handler=lambda event: steps.append(f"plugin got {event.event_type}"),
    )
    for event_type in (EventType.LISTENER_STOPPED, EventType.LISTENER_REMOVED):
        events_service.register_event_handler_to_event_type(
            event_type=event_type, event_handler=event_hook.on_triggered
        )

    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: [listener]
    )
    monkeypatch.setattr(
        services.listeners_service, "stop_listener_by_listener_id", stop_listener
    )
    monkeypatch.setattr(services.plugins_service, "get_all_plugins", lambda: [plugin])
    monkeypatch.setattr(
        services.event_hooks_service, "get_all_event_hooks", lambda: [event_hook]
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
async def test_event_hooks_are_unsubscribed_before_they_tear_down(server, monkeypatch):
    server, services = server
    events_service = services.events_service
    steps = []
    event_hook_a = _fake_extension("event hook a", steps)
    event_hook_b = _fake_extension("event hook b", steps)

    async def tear_down_a():
        steps.append("teardown event hook a")
        await events_service.trigger_event(event_type=EventType.LISTENER_REMOVED)

    event_hook_a.on_teardown = AsyncMock(side_effect=tear_down_a)
    for name, event_hook in (("a", event_hook_a), ("b", event_hook_b)):
        event_hook.on_triggered = AsyncMock(
            side_effect=lambda event, name=name: steps.append(f"event hook {name} got")
        )
        events_service.register_event_handler_to_event_type(
            event_type=EventType.LISTENER_REMOVED,
            event_handler=event_hook.on_triggered,
        )
    monkeypatch.setattr(
        services.event_hooks_service,
        "get_all_event_hooks",
        lambda: [event_hook_a, event_hook_b],
    )

    await server._server_shutdown_procedure()

    # Neither hook, not even one still waiting to tear down, gets the event a hook
    # emits from its own teardown.
    assert steps == ["teardown event hook a", "teardown event hook b"]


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
    event_hook = _fake_extension("event hook", [])
    monkeypatch.setattr(
        services.event_hooks_service, "get_all_event_hooks", lambda: [event_hook]
    )

    try:
        await asyncio.wait_for(server._server_shutdown_procedure(), timeout=5)
    finally:
        hang.set()
        await wait_for_background_tasks(timeout=5)

    event_hook.on_teardown.assert_awaited_once()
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
    services.plugins_service.register_plugin(plugin=plugin)
    # `start` returns as soon as the run loop is scheduled, before it reaches RUNNING.
    await plugin.start()
    assert plugin.status.state == State.STARTED

    await server._server_shutdown_procedure()

    assert plugin.status.state == State.STOPPED


def _starting_extension(name, steps):
    """A stand-in that is still starting, and reaches RUNNING once its start is waited for."""
    extension = MagicMock(name=name)
    extension.status.state = State.STARTED

    async def wait_until_started():
        steps.append(f"wait {name}")
        extension.status.state = State.RUNNING

    extension.wait_until_started = wait_until_started
    extension.on_teardown = AsyncMock()
    return extension


@pytest.mark.anyio
async def test_shutdown_waits_for_every_starting_component_then_stops_it(
    server, monkeypatch
):
    server, services = server
    steps = []
    listener = _starting_extension("listener", steps)
    generator = _starting_extension("generator", steps)
    plugin = _starting_extension("plugin", steps)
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
    monkeypatch.setattr(services.plugins_service, "get_all_plugins", lambda: [plugin])
    monkeypatch.setattr(
        services.plugins_service,
        "stop_plugin_by_plugin_id",
        AsyncMock(side_effect=lambda **kwargs: steps.append("stop plugin")),
    )

    await server._server_shutdown_procedure()

    assert steps == [
        "wait listener",
        "stop listener",
        "wait generator",
        "stop generator",
        "wait plugin",
        "stop plugin",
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
    services.plugins_service.register_plugin(plugin=plugin)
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
