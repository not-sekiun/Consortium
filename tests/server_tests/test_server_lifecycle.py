import asyncio
import pathlib

import pytest
from fastapi import APIRouter
from loguru import logger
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

_MOCK_PROFILES = pathlib.Path(__file__).parents[1] / "api_tests" / "mocks"


@pytest.fixture
def anyio_backend():
    return "asyncio"


def _build(tmp_path, database=None):
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            local_port=0,
            database=database,
            # Keeps the extensions installed in `consortium/extensions` out.
            disabled_extension_types="all",
        ),
        logging_config=LoggingConfigModel(),
        server_data_directory=tmp_path,
    )
    server = Server(
        services=services,
        in_memory_admin_username="root",
        in_memory_admin_password=SecretStr("root-secret"),
    )
    return server, services


@pytest.fixture
def server(tmp_path):
    return _build(tmp_path)


# `serve` runs Uvicorn until a signal stops it. The tests drive the whole lifecycle
# through `start_server`, so serving is replaced by what the test does while the server
# is up, and the real startup and shutdown run around it.
def _serve(monkeypatch, services, while_serving=None):
    async def serve():
        if while_serving is not None:
            await while_serving()

    monkeypatch.setattr(services.app_service, "serve", serve)


# The server loads extensions from the fixed `consortium/extensions` directory, which a
# test cannot add to. Loading is replaced by what an extension would do while it loads.
def _load_extensions_with(monkeypatch, services, on_load):
    async def load_framework_extensions(**kwargs):
        await on_load()

    monkeypatch.setattr(
        services.extensions_service,
        "load_framework_extensions",
        load_framework_extensions,
    )


def _defaults(template):
    return {option.name: option.default_value for option in template.options.values()}


async def _create_listener_and_generator(services):
    for folder in ("mock_listener_1", "mock_agent_1"):
        await services.extensions_service.load_extension_from_directory(
            directory=_MOCK_PROFILES / folder
        )
    listener_template = (
        services.listener_templates_service.get_listener_template_by_label(
            "consortium.listeners.mock_1"
        )
    )
    listener = services.listeners_service.create_listener_from_listener_template_by_listener_template_id(
        listener_template_id=listener_template.listener_template_id,
        parameters=_defaults(listener_template),
    )
    agent_template = services.agent_templates_service.get_agent_template_by_label(
        "consortium.agents.mock_1"
    )
    generator = services.agent_generators_service.create_agent_generator_from_agent_template_by_agent_template_id(
        agent_template_id=agent_template.agent_template_id,
        parameters=_defaults(agent_template),
    )
    return listener, generator


async def _start(services, listener, generator, blocking):
    await services.listeners_service.start_listener_by_listener_id(
        listener_id=listener.listener_id, blocking=blocking
    )
    await services.agent_generators_service.start_agent_generator_by_agent_generator_id(
        agent_generator_id=generator.agent_generator_id, blocking=blocking
    )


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


class _ObservingPlugin(BasePlugin):
    """A plugin that records, as it tears down, what it can still see and use."""

    label = "tests.server.observing_plugin"
    name = "Observing plugin"
    description = "Records the server's state at its teardown."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"test"}
    autostart = False

    def __init__(self, steps, listener, generator):
        super().__init__()
        self._steps = steps
        self._listener = listener
        self._generator = generator

    async def on_teardown(self):
        accounts = await self.services.user_accounts_service.get_all_user_accounts()
        self._steps.append(
            (
                "teardown",
                self._listener.status.state,
                self._generator.status.state,
                len(accounts),
            )
        )


@pytest.mark.anyio
async def test_routes_are_frozen_before_the_server_start_event(server, monkeypatch):
    server, services = server
    errors = []

    def add_route_on_start(event):
        try:
            services.app_service.include_router(
                APIRouter(), extension_label=_ParkedPlugin.label, prefix="/late"
            )
        except AppConfigurationFrozenError as exc:
            errors.append(exc)

    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=add_route_on_start
    )
    _serve(monkeypatch, services)

    await server.start_server()

    assert len(errors) == 1


@pytest.mark.anyio
async def test_extensions_load_with_accounts_and_roles_ready_and_routes_still_open(
    server, monkeypatch
):
    server, services = server
    seen = {}

    async def on_load():
        accounts = await services.user_accounts_service.get_all_user_accounts()
        seen["accounts"] = [account.username for account in accounts]
        seen["roles"] = len(await services.authorization_service.get_all_roles())
        # Raises once the routes are frozen.
        services.app_service.include_router(
            APIRouter(), extension_label=_ParkedPlugin.label, prefix="/early"
        )

    _load_extensions_with(monkeypatch, services, on_load)
    _serve(monkeypatch, services)

    await server.start_server()

    assert seen["accounts"] == ["root"]
    assert seen["roles"] > 0


@pytest.mark.anyio
async def test_startup_loads_no_extension_of_a_type_the_config_disables(
    server, monkeypatch
):
    server, services = server
    loaded = []

    async def while_serving():
        loaded.extend(services.extensions_service.get_extensions())

    _serve(monkeypatch, services, while_serving=while_serving)

    await server.start_server()

    assert loaded == []


@pytest.mark.anyio
async def test_extensions_load_after_the_repositories(tmp_path, monkeypatch):
    database = f"sqlite+aiosqlite:///{(tmp_path / 'consortium.db').as_posix()}"
    first_server, first_services = _build(tmp_path, database=database)
    created = []

    async def create_asset():
        created.append(
            await first_services.assets_service.create_asset_file(
                content=b"seed", name="seed"
            )
        )

    _serve(monkeypatch, first_services, while_serving=create_asset)
    await first_server.start_server()

    server, services = _build(tmp_path, database=database)
    seen = []

    async def on_load():
        seen.extend(
            asset.resource_id for asset in services.assets_service.get_all_assets()
        )

    _load_extensions_with(monkeypatch, services, on_load)
    _serve(monkeypatch, services)

    await server.start_server()

    assert seen == [created[0].resource_id]


@pytest.mark.anyio
async def test_a_route_conflict_aborts_startup_before_the_start_event_and_shuts_down(
    server, monkeypatch
):
    server, services = server
    started = []
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=started.append
    )

    async def register_conflicting_routes():
        router = APIRouter()
        router.add_api_route("/hello", lambda: None)
        services.app_service.include_router(
            router, extension_label=_ParkedPlugin.label, prefix="/ui"
        )
        # A route added straight onto the app after the plugin registered is only
        # caught when the routes are frozen.
        services.app_service.get_app().add_api_route("/ui/hello", lambda: None)

    _load_extensions_with(monkeypatch, services, register_conflicting_routes)
    _serve(monkeypatch, services)

    with pytest.raises(AppRegistrationConflictError):
        await server.start_server()

    assert started == []
    assert not services.database_service.is_started


@pytest.mark.anyio
async def test_a_failure_loading_the_extensions_aborts_startup_and_shuts_down(
    server, monkeypatch
):
    # What makes the extensions service raise (a plugin that registered HTTP routes and
    # then failed to start, for example) is covered with the extensions service. Here it
    # is that the error reaches the caller, the start is not announced, and the server
    # still shuts down.
    server, services = server
    started = []
    services.events_service.register_event_handler_to_event_type(
        event_type=EventType.START_SERVER, event_handler=started.append
    )

    async def fail():
        raise AppRegistrationConflictError("conflict")

    _load_extensions_with(monkeypatch, services, fail)
    _serve(monkeypatch, services)

    with pytest.raises(AppRegistrationConflictError):
        await server.start_server()

    assert started == []
    assert not services.database_service.is_started


def test_only_the_server_can_load_and_unload_extensions(server):
    _, services = server

    assert not hasattr(
        services.to_extension_services(extension_label="acme.extension"),
        "extensions_service",
    )


@pytest.mark.anyio
async def test_shutdown_stops_listeners_and_generators_before_the_extensions_and_the_database_last(
    server, monkeypatch
):
    server, services = server
    steps = []

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        await _start(services, listener, generator, blocking=True)
        services.events_service.register_event_handler_to_event_type(
            event_type=EventType.STOP_SERVER,
            event_handler=lambda event: steps.append(
                ("stop event", listener.status.state, generator.status.state)
            ),
        )
        await services.extensions_service.load_extension(
            loaded=_ObservingPlugin(steps, listener, generator),
            kind=services.plugin_kind,
        )

    _serve(monkeypatch, services, while_serving)

    await server.start_server()

    assert steps == [
        ("stop event", State.RUNNING, State.RUNNING),
        # The plugin tears down after both stopped, and can still use the database.
        ("teardown", State.STOPPED, State.STOPPED, 1),
    ]
    assert not services.database_service.is_started


@pytest.mark.anyio
async def test_events_emitted_during_shutdown_arrive_before_teardown(
    server, monkeypatch
):
    server, services = server
    events_service = services.events_service
    steps = []
    plugin = _SteppedPlugin(
        steps,
        emit_on_teardown=lambda: run_async_background_task(
            events_service.trigger_event(event_type=EventType.LISTENER_REMOVED)
        ),
    )
    event_hook = _SteppedEventHook(steps)

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        await _start(services, listener, generator, blocking=True)
        await services.extensions_service.load_extension(
            loaded=plugin, kind=services.plugin_kind
        )
        await services.extensions_service.load_extension(
            loaded=event_hook, kind=services.event_hook_kind
        )

    _serve(monkeypatch, services, while_serving)

    await server.start_server()

    # The listener's stop event reaches the event hook before the plugins tear down.
    assert steps.index(f"event hook got {EventType.LISTENER_STOPPED}") < steps.index(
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
    # The wait has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_PENDING_EVENTS_TIMEOUT_SECONDS", 0.05)
    hang = asyncio.Event()
    steps = []
    warnings = []
    sink_ids = []

    async def hung_handler(event):
        await hang.wait()

    async def while_serving():
        services.events_service.register_event_handler_to_event_type(
            event_type=EventType.LISTENER_STOPPED, event_handler=hung_handler
        )
        run_async_background_task(
            services.events_service.trigger_event(event_type=EventType.LISTENER_STOPPED)
        )
        await services.extensions_service.load_extension(
            loaded=_SteppedPlugin(steps), kind=services.plugin_kind
        )
        await services.extensions_service.load_extension(
            loaded=_SteppedEventHook(steps), kind=services.event_hook_kind
        )
        # Only what the server warns about while it shuts down.
        sink_ids.append(
            logger.add(
                warnings.append,
                level="WARNING",
                filter=lambda record: record["extra"].get("logger_name") == "Server",
            )
        )

    _serve(monkeypatch, services, while_serving)

    try:
        await asyncio.wait_for(server.start_server(), timeout=5)
    finally:
        for sink_id in sink_ids:
            logger.remove(sink_id)
        hang.set()
        await wait_for_background_tasks(timeout=5)

    assert [step for step in steps if step.startswith("teardown")] == [
        "teardown plugin",
        "teardown event hook",
    ]
    # Given up on before the plugins tear down, and not waited for again before the
    # event hooks do.
    assert len(warnings) == 1


@pytest.mark.anyio
async def test_shutdown_stops_a_plugin_whose_run_loop_has_not_begun(
    server, monkeypatch
):
    server, services = server
    plugin = _ParkedPlugin()

    async def while_serving():
        await services.extensions_service.load_extension(
            loaded=plugin, kind=services.plugin_kind
        )
        # `start` returns as soon as the run loop is scheduled, before it reaches
        # RUNNING.
        await plugin.start()
        assert plugin.status.state == State.STARTED

    _serve(monkeypatch, services, while_serving)

    await server.start_server()

    assert plugin.status.state == State.STOPPED


@pytest.mark.anyio
async def test_shutdown_waits_for_a_starting_listener_and_generator_then_stops_them(
    server, monkeypatch
):
    server, services = server
    runnables = []

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        runnables.extend([listener, generator])
        await _start(services, listener, generator, blocking=False)
        assert [runnable.status.state for runnable in runnables] == [
            State.STARTED,
            State.STARTED,
        ]

    _serve(monkeypatch, services, while_serving)

    await server.start_server()

    assert [runnable.status.state for runnable in runnables] == [
        State.STOPPED,
        State.STOPPED,
    ]


@pytest.mark.anyio
async def test_a_start_that_hangs_does_not_stall_shutdown(server, monkeypatch):
    server, services = server
    # The wait has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_PENDING_START_TIMEOUT_SECONDS", 0.05)
    release = asyncio.Event()

    class _HangingPlugin(_ParkedPlugin):
        label = "tests.server.hanging_plugin"

        async def on_started(self):
            await release.wait()

    plugin = _HangingPlugin()
    starts = []

    async def while_serving():
        await services.extensions_service.load_extension(
            loaded=plugin, kind=services.plugin_kind
        )
        starts.append(asyncio.create_task(plugin.start()))
        await asyncio.sleep(0)
        assert plugin.status.state == State.STARTED

    _serve(monkeypatch, services, while_serving)

    try:
        async with asyncio.timeout(5):
            await server.start_server()
    finally:
        release.set()
        for start in starts:
            await start
        await plugin.wait_until_started()
        await plugin.stop()
