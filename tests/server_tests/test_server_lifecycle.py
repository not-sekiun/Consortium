import asyncio
import contextlib
import datetime
import pathlib
import socket
import sys
import uuid

import httpx2
import pytest
from fastapi import APIRouter, FastAPI
from fastapi.responses import StreamingResponse
from loguru import logger

from consortium.api.models.enums import EventType, State, TaskState
from consortium.framework.agents import AgentLifecycleEvent, BaseAgentHook
from consortium.framework.event_hooks import BaseEventHook
from consortium.framework.framework_exceptions import PluginStartError
from consortium.framework.objects.role_objects import RoleReference
from consortium.framework.plugins import BasePlugin
from consortium.framework.service_exceptions.app_service_exceptions import (
    AppConfigurationFrozenError,
    AppLifecycleError,
    AppRegistrationConflictError,
)
from consortium.framework.signal_exceptions.listeners_signal_exceptions import (
    ListenerStopError,
)
from consortium.server import server as server_module
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    DatabaseConfigModel,
    ExtensionsConfigModel,
    ExtensionTimeoutsConfigModel,
    GrpcConfigModel,
    InMemoryAdminConfigModel,
    ServerConfigModel,
    SessionsConfigModel,
    SSLConfigModel,
)
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from consortium.server.utils import background_task_utils
from consortium.server.utils.background_task_utils import (
    run_async_background_task,
    wait_for_background_tasks,
)
from tests.server_helpers import run_server

_MOCK_PROFILES = pathlib.Path(__file__).parents[1] / "api_tests" / "mocks"


@pytest.fixture
def anyio_backend():
    return "asyncio"


# Keeps the extensions installed in `consortium/extensions` out.
def _extensions(**limits):
    return ExtensionsConfigModel(
        disabled_types="all", timeouts=ExtensionTimeoutsConfigModel(**limits)
    )


def _build(tmp_path, **config):
    services = build_server_services(
        server_config=ServerConfigModel(
            local_host="127.0.0.1",
            **{
                "local_port": 0,
                "extensions": _extensions(),
                "database": DatabaseConfigModel(
                    in_memory_admin=InMemoryAdminConfigModel(username="root")
                ),
                **config,
            },
        ),
        logging_config=LoggingConfigModel(),
        log_color=False,
        server_data_directory=tmp_path,
    )
    server = Server(services=services)
    return server, services


@pytest.fixture
def server(tmp_path):
    return _build(tmp_path)


# The server loads extensions from the fixed `consortium/extensions` directory, which a
# test cannot add to. Loading is replaced by what an extension would do while it loads.
def _load_extensions_with(monkeypatch, services, on_load):
    async def load_all(**kwargs):
        await on_load()

    monkeypatch.setattr(
        services.extensions,
        "load_all",
        load_all,
    )


def _defaults(template):
    return {option.name: option.default_value for option in template.options.values()}


async def _create_listener_and_generator(services):
    for folder in ("mock_listener_1", "mock_handler_1", "mock_agent_1"):
        await services.extensions.load_from_directory(directory=_MOCK_PROFILES / folder)
    listener_template = services.listener_templates.get_by_label(
        "consortium.listeners.mock_1"
    )
    listener = services.listeners.create(
        listener_template_id=listener_template.listener_template_id,
        parameters=_defaults(listener_template),
    )
    agent_template = services.agent_templates.get_by_label("consortium.agents.mock_1")
    generator = services.agent_generators.create(
        agent_template_id=agent_template.agent_template_id,
        parameters=_defaults(agent_template),
    )
    return listener, generator


async def _start(services, listener, generator):
    await services.listeners.start(listener_id=listener.listener_id, blocking=True)
    await services.agent_generators.start(
        agent_generator_id=generator.agent_generator_id, blocking=True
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
    event_types = {EventType.LISTENER_STOPPED, EventType.LISTENER_DELETED}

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
        accounts = await self.services.user_accounts.get_all()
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
            services.app.include_router(
                APIRouter(), extension_label=_ParkedPlugin.label, prefix="/late"
            )
        except AppConfigurationFrozenError as exc:
            errors.append(exc)

    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=add_route_on_start
    )

    await run_server(server, services)

    assert len(errors) == 1


@pytest.mark.anyio
async def test_a_start_event_handler_that_does_not_end_does_not_block_the_stop(
    server, monkeypatch
):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_STOP_TIMEOUT_SECONDS", 0.2)
    server, services = server
    entered, release = asyncio.Event(), asyncio.Event()

    async def ignores_its_cancellation(event):
        entered.set()
        while not release.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await release.wait()

    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=ignores_its_cancellation
    )
    try:
        await asyncio.wait_for(run_server(server, services, entered.wait), 10)
    finally:
        release.set()


@pytest.mark.anyio
async def test_extensions_load_with_accounts_and_roles_ready_and_routes_still_open(
    server, monkeypatch
):
    server, services = server
    seen = {}

    async def on_load():
        accounts = await services.user_accounts.get_all()
        seen["accounts"] = [account.username for account in accounts]
        seen["roles"] = len(await services.authorization.get_all_roles())
        # Raises once the routes are frozen.
        services.app.include_router(
            APIRouter(), extension_label=_ParkedPlugin.label, prefix="/early"
        )

    _load_extensions_with(monkeypatch, services, on_load)

    await run_server(server, services)

    assert seen["accounts"] == ["root"]
    assert seen["roles"] > 0


@pytest.mark.anyio
async def test_startup_loads_no_extension_of_a_type_the_config_disables(
    server, monkeypatch
):
    server, services = server
    loaded = []

    async def while_serving():
        loaded.extend(services.extensions.get_all())

    await run_server(server, services, while_serving)

    assert loaded == []


@pytest.mark.anyio
async def test_extensions_load_after_the_repositories(tmp_path, monkeypatch):
    database = DatabaseConfigModel(
        url=f"sqlite+aiosqlite:///{(tmp_path / 'consortium.db').as_posix()}"
    )
    first_server, first_services = _build(tmp_path, database=database)
    created = []

    async def create_asset():
        created.append(
            await first_services.assets.create_file(content=b"seed", name="seed")
        )

    await run_server(first_server, first_services, create_asset)

    server, services = _build(tmp_path, database=database)
    seen = []

    async def on_load():
        seen.extend(asset.resource_id for asset in services.assets.get_all())

    _load_extensions_with(monkeypatch, services, on_load)

    await run_server(server, services)

    assert seen == [created[0].resource_id]


@pytest.fixture
def port():
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return free.getsockname()[1]


def _client(port):
    return httpx2.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5)


# Mounts a public app under `/plugin` as an extension does while it loads. An event hook
# owns it, since a hook serves for as long as it is loaded.
def _mount_while_loading(monkeypatch, services, child, lifespan=None):
    async def on_load():
        hook = _SteppedEventHook([])
        await services.extensions.load(loaded=hook, kind=services.event_hook_kind)
        services.app.mount(
            path="/plugin",
            app=child,
            extension_label=hook.label,
            auth="public",
            lifespan=lifespan,
        )

    _load_extensions_with(monkeypatch, services, on_load)


@pytest.mark.anyio
async def test_the_server_accepts_requests_when_it_announces_its_start(tmp_path, port):
    server, services = _build(tmp_path, local_port=port, server_header="custom")
    connected = []
    responses = []

    def connect_on_start(event):
        # Blocks the event loop, so a server that is not listening yet cannot begin to.
        with socket.create_connection(("127.0.0.1", port), timeout=0.3):
            connected.append(True)

    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=connect_on_start
    )

    async def while_serving():
        async with _client(port) as client:
            responses.append(await client.get("/docs"))

    await run_server(server, services, while_serving)

    assert connected == [True]
    assert responses[0].status_code == 200
    assert responses[0].headers["server"] == "custom"


# A client that sends its next request just as the server closes the connection gets an error.
# aiohttp clients keep a connection for 15 seconds. Waiting for longer than the 5 seconds that
# uvicorn does on its own shows that the server has a limit of its own.
@pytest.mark.anyio
async def test_an_idle_connection_is_kept_for_the_next_request(tmp_path, port):
    server, services = _build(tmp_path, local_port=port)
    status_lines = []

    async def while_serving():
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        for idle_seconds in (0, 6):
            await asyncio.sleep(idle_seconds)
            writer.write(b"GET /docs HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            head = await reader.readuntil(b"\r\n\r\n")
            status_lines.append(head.split(b"\r\n")[0])
            length = head.lower().split(b"content-length: ")[1].split(b"\r\n")[0]
            await reader.readexactly(int(length))
        writer.close()

    await run_server(server, services, while_serving)

    assert status_lines == [b"HTTP/1.1 200 OK"] * 2


@pytest.mark.anyio
@pytest.mark.parametrize("is_grpc_port", [False, True])
async def test_a_taken_port_is_reported_before_anything_loads(
    tmp_path, port, monkeypatch, is_grpc_port
):
    server, services = _build(
        tmp_path,
        **{"grpc": GrpcConfigModel(enabled=True, local_port=port)}
        if is_grpc_port
        else {"local_port": port},
    )
    steps = []

    async def on_load():
        steps.append("load")

    _load_extensions_with(monkeypatch, services, on_load)
    for event_type in (EventType.SERVER_STARTED, EventType.SERVER_STOPPING):
        services.events.register_handler(
            event_type=event_type,
            event_handler=lambda event: steps.append(event.event_type),
        )

    with socket.socket() as other:
        other.bind(("127.0.0.1", port))
        other.listen()
        await server.start_server()

    assert steps == []
    assert not services.database.is_started


@pytest.mark.anyio
async def test_enabling_grpc_without_installing_it_is_reported_before_anything_loads(
    tmp_path, port, monkeypatch
):
    server, services = _build(
        tmp_path, grpc=GrpcConfigModel(enabled=True, local_port=port)
    )
    # What `import grpc` finds if it is not installed.
    monkeypatch.setitem(sys.modules, "grpc", None)
    messages = []
    handler_id = logger.add(messages.append, level="ERROR")

    await server.start_server()

    logger.remove(handler_id)
    assert "--extra grpc" in "".join(messages)
    assert not services.database.is_started


@pytest.mark.anyio
async def test_an_unusable_certificate_fails_the_start(tmp_path):
    key, certificate = tmp_path / "test.key", tmp_path / "test.crt"
    key.write_text("key")
    certificate.write_text("certificate")
    server, services = _build(
        tmp_path, ssl=SSLConfigModel(keyfile=key, certfile=certificate)
    )
    started = []
    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=started.append
    )

    with pytest.raises(AppLifecycleError):
        await server.start_server()

    assert started == []


@pytest.mark.anyio
async def test_an_open_stream_ends_at_the_time_limit_and_lifespans_still_exit(
    tmp_path, port, monkeypatch
):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_OPEN_REQUESTS_TIMEOUT_SECONDS", 1)
    server, services = _build(tmp_path, local_port=port)
    child = FastAPI()
    steps = []
    streams = []

    @child.get("/stream")
    async def stream():
        async def chunks():
            try:
                yield b"first"
                await asyncio.Event().wait()
            finally:
                steps.append("stream ended")

        return StreamingResponse(chunks())

    @contextlib.asynccontextmanager
    async def lifespan(app):
        yield
        steps.append("lifespan exited")

    _mount_while_loading(monkeypatch, services, child, lifespan=lifespan)

    async with contextlib.AsyncExitStack() as open_client:

        async def while_serving():
            client = await open_client.enter_async_context(_client(port))
            response = await client.send(
                client.build_request("GET", "/plugin/stream"), stream=True
            )
            # Kept, because the connection closes once the iterator is garbage collected.
            streams.append(response.aiter_bytes())
            assert await anext(streams[0]) == b"first"

        async with asyncio.timeout(10):
            await run_server(server, services, while_serving)

    assert steps == ["stream ended", "lifespan exited"]


@pytest.mark.anyio
@pytest.mark.parametrize("handler_ends", [True, False], ids=["fails", "hangs"])
async def test_a_bad_start_event_handler_neither_stops_nor_holds_up_the_server(
    tmp_path, port, handler_ends
):
    server, services = _build(tmp_path, local_port=port)
    statuses = []

    async def bad_handler(event):
        if handler_ends:
            raise RuntimeError("handler boom")
        await asyncio.Event().wait()

    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=bad_handler
    )

    async def while_serving():
        async with _client(port) as client:
            statuses.append((await client.get("/docs")).status_code)

    async with asyncio.timeout(5):
        await run_server(server, services, while_serving)

    assert statuses == [200]


@pytest.mark.anyio
async def test_a_failing_lifespan_does_not_stop_the_server(tmp_path, port, monkeypatch):
    server, services = _build(tmp_path, local_port=port)

    @contextlib.asynccontextmanager
    async def failing(app):
        raise RuntimeError("lifespan boom")
        yield

    _mount_while_loading(monkeypatch, services, FastAPI(), lifespan=failing)
    statuses = []

    async def while_serving():
        async with _client(port) as client:
            for path in ("/plugin/docs", "/docs"):
                statuses.append((await client.get(path)).status_code)

    await run_server(server, services, while_serving)

    assert statuses == [503, 200]


@pytest.mark.anyio
async def test_a_failure_loading_the_extensions_aborts_startup_and_shuts_down(
    server, monkeypatch
):
    # What makes the extensions service raise (an extensions directory that cannot be
    # scanned, for example) is covered with the extensions service. Here it
    # is that the error reaches the caller, the start is not announced, and the server
    # still shuts down.
    server, services = server
    started = []
    services.events.register_handler(
        event_type=EventType.SERVER_STARTED, event_handler=started.append
    )

    async def fail():
        raise AppRegistrationConflictError("conflict")

    _load_extensions_with(monkeypatch, services, fail)

    with pytest.raises(AppRegistrationConflictError):
        await run_server(server, services)

    assert started == []
    assert not services.database.is_started


def test_only_the_server_can_load_and_unload_extensions(server):
    _, services = server

    assert not hasattr(
        services.to_extension_services(extension_label="acme.extension"),
        "extensions",
    )


@pytest.mark.anyio
async def test_shutdown_stops_listeners_and_generators_before_the_extensions_and_the_database_last(
    server, monkeypatch
):
    server, services = server
    steps = []

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        await _start(services, listener, generator)
        services.events.register_handler(
            event_type=EventType.SERVER_STOPPING,
            event_handler=lambda event: steps.append(
                ("stop event", listener.status.state, generator.status.state)
            ),
        )
        await services.extensions.load(
            loaded=_ObservingPlugin(steps, listener, generator),
            kind=services.plugin_kind,
        )

    await run_server(server, services, while_serving)

    assert steps == [
        ("stop event", State.RUNNING, State.RUNNING),
        # The plugin tears down after both stopped, and can still use the database.
        ("teardown", State.STOPPED, State.STOPPED, 1),
    ]
    assert not services.database.is_started


# A capability can use any extension, so none of them runs on while they are torn down.
@pytest.mark.anyio
async def test_shutdown_ends_the_running_tasks_before_the_extensions(server):
    server, services = server
    tasks_at_teardown = []

    class _TaskObservingPlugin(_ParkedPlugin):
        async def on_teardown(self):
            tasks_at_teardown.extend(await services.tasks.get_all())

    async def while_serving():
        listener, _ = await _create_listener_and_generator(services)
        agent = await services.agents.register(
            listener_id=listener.listener_id, agent_type="mock_alpha"
        )
        await services.agents.task(
            agent_id=agent.agent_id, command="mock_blocking_cmd", arguments={}
        )
        await services.extensions.load(
            loaded=_TaskObservingPlugin(), kind=services.plugin_kind
        )

    await run_server(server, services, while_serving)

    [task] = tasks_at_teardown
    assert task.state == TaskState.ERRORED


@pytest.mark.anyio
async def test_shutdown_lets_a_check_in_hook_finish_before_the_extensions(server):
    server, services = server
    steps = []

    class _SlowCheckInHook(BaseAgentHook):
        name = "slow-check-in"
        execution_triggers = {AgentLifecycleEvent.ON_CHECKED_IN}

        async def on_execute(self, event):
            await asyncio.sleep(0.5)
            steps.append("check-in hook done")

    async def while_serving():
        listener, _ = await _create_listener_and_generator(services)
        agent = await services.agents.register(
            listener_id=listener.listener_id, agent_type="mock_alpha"
        )
        agent.agent_handler.hooks = (_SlowCheckInHook,)
        await services.extensions.load(
            loaded=_SteppedPlugin(steps=steps), kind=services.plugin_kind
        )

        # During the shutdown, so that the hook is still running when it gets to the
        # extensions.
        async def check_in(event):
            services.agents.check_in(agent_id=agent.agent_id)

        services.events.register_handler(
            event_type=EventType.SERVER_STOPPING, event_handler=check_in
        )

    await run_server(server, services, while_serving)

    assert steps == ["check-in hook done", "teardown plugin"]


@pytest.mark.anyio
async def test_shutdown_drains_tasks_submitted_during_extension_teardown(tmp_path):
    database = DatabaseConfigModel(
        url=f"sqlite+aiosqlite:///{(tmp_path / 'consortium.db').as_posix()}"
    )
    server, services = _build(tmp_path=tmp_path, database=database)
    late_task_ids: list[uuid.UUID] = []
    completion_entered = asyncio.Event()
    release_completion = asyncio.Event()

    async def _on_task_completed(event):
        if event.data["task"]["task_id"] in {str(tid) for tid in late_task_ids}:
            completion_entered.set()
            await release_completion.wait()

    class _LateTaskingPlugin(_ParkedPlugin):
        label = "tests.server.late_tasking_plugin"

        def __init__(self, agent_id):
            super().__init__()
            self._agent_id = agent_id

        async def on_teardown(self):
            task = await services.agents.task(
                agent_id=self._agent_id, command="mock_blocking_cmd", arguments={}
            )
            late_task_ids.append(task.task_id)

    async def while_serving():
        listener, _ = await _create_listener_and_generator(services=services)
        agent = await services.agents.register(
            listener_id=listener.listener_id, agent_type="mock_alpha"
        )
        services.events.register_handler(
            event_type=EventType.TASK_COMPLETED,
            event_handler=_on_task_completed,
        )
        await services.extensions.load(
            loaded=_LateTaskingPlugin(agent_id=agent.agent_id),
            kind=services.plugin_kind,
        )

    shutdown_run = asyncio.create_task(
        run_server(server=server, services=services, while_serving=while_serving)
    )
    try:
        await asyncio.wait_for(completion_entered.wait(), timeout=10)
        # Shutdown must wait for the late task's completion announcement before stopping
        # the database.
        assert services.database.is_started
    finally:
        release_completion.set()
    await asyncio.wait_for(shutdown_run, timeout=10)

    assert len(late_task_ids) == 1
    # No public property exposes active execution tasks; verify zero remain after stop.
    assert not services.task_execution._execution_runs
    assert not services.database.is_started

    # Reopen the database directly to confirm the late task was saved as ERRORED before
    # database shutdown rather than left QUEUED.
    _, check_services = _build(tmp_path=tmp_path, database=database)
    await check_services.database.start()
    try:
        saved = await check_services.tasks.get(task_id=late_task_ids[0])
        assert saved.state == TaskState.ERRORED
    finally:
        await check_services.database.stop()


# `state` is the one they are left in: the stop itself did not happen, or only the run went on.
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("stuck_in", "state"),
    [
        ("stop hook", State.CANCELLED),
        ("refused stop", State.CANCELLED),
        ("run", State.STOPPED),
    ],
)
async def test_what_does_not_stop_is_cancelled_before_the_extensions_are_torn_down(
    tmp_path, monkeypatch, stuck_in, state
):
    # The limit has no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_STOP_TIMEOUT_SECONDS", 0.2)
    server, services = _build(tmp_path, extensions=_extensions(shutdown=0.2))
    steps = []

    async def never_returns(*args):
        await asyncio.Event().wait()

    async def refuses():
        raise ListenerStopError("Busy.")

    async def runs_on():
        try:
            await never_returns()
        finally:
            steps.append("run ended")

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        for runnable in (listener, generator):
            monkeypatch.setattr(runnable, "on_running", runs_on)
            if stuck_in != "run":
                monkeypatch.setattr(
                    runnable,
                    "on_stopped",
                    never_returns if stuck_in == "stop hook" else refuses,
                )
        await _start(services, listener, generator)
        services.events.register_handler(
            event_type=EventType.SERVER_STOPPING, event_handler=never_returns
        )
        await services.extensions.load(
            loaded=_ObservingPlugin(steps, listener, generator),
            kind=services.plugin_kind,
        )

    async with asyncio.timeout(20):
        await run_server(server, services, while_serving)

    assert steps == ["run ended", "run ended", ("teardown", state, state, 1)]
    assert not services.database.is_started


@pytest.mark.anyio
@pytest.mark.parametrize("hook", ["on_stopped", "on_cancelled"])
async def test_hooks_that_ignore_their_cancellation_do_not_block_the_shutdown(
    tmp_path, monkeypatch, hook
):
    # These limits have no public setting; shortened so the test does not take seconds.
    monkeypatch.setattr(server_module, "_STOP_TIMEOUT_SECONDS", 0.1)
    monkeypatch.setattr(background_task_utils, "_CANCEL_TIMEOUT_SECONDS", 0.1)
    server, services = _build(tmp_path, extensions=_extensions(shutdown=0.1))
    entered, ended_runs, release = [], [], asyncio.Event()

    def ignores_its_cancellation(name):
        async def run(*args):
            entered.append(name)
            while not release.is_set():
                with contextlib.suppress(asyncio.CancelledError):
                    await release.wait()

        return run

    def runs_until_cancelled(name):
        async def run():
            try:
                await asyncio.Event().wait()
            finally:
                ended_runs.append(name)

        return run

    async def refuses():
        raise ListenerStopError("Busy.")

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        plugin = _ParkedPlugin()
        for runnable in (listener, generator, plugin):
            monkeypatch.setattr(
                runnable, "on_running", runs_until_cancelled(type(runnable).__name__)
            )
            # A refused stop is what gets a runnable cancelled.
            monkeypatch.setattr(runnable, "on_stopped", refuses)
            monkeypatch.setattr(
                runnable, hook, ignores_its_cancellation(type(runnable).__name__)
            )
        await _start(services, listener, generator)
        await services.extensions.load(loaded=plugin, kind=services.plugin_kind)
        await plugin.start()
        await plugin.wait_until_started()
        services.events.register_handler(
            event_type=EventType.SERVER_STOPPING,
            event_handler=ignores_its_cancellation("event"),
        )

    running = asyncio.create_task(run_server(server, services, while_serving))
    try:
        done, _ = await asyncio.wait({running}, timeout=10)
        assert done
        assert not services.database.is_started
        assert len(entered) == 4
        assert len(ended_runs) == 3
    finally:
        # Lets a shutdown that is blocked end, so that the test fails and does not hang.
        release.set()
        await running


@pytest.mark.anyio
async def test_events_emitted_during_shutdown_arrive_before_teardown(
    server, monkeypatch
):
    server, services = server
    events_service = services.events
    steps = []
    plugin = _SteppedPlugin(
        steps,
        emit_on_teardown=lambda: run_async_background_task(
            events_service.trigger(event_type=EventType.LISTENER_DELETED)
        ),
    )
    event_hook = _SteppedEventHook(steps)

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        await _start(services, listener, generator)
        await services.extensions.load(loaded=plugin, kind=services.plugin_kind)
        await services.extensions.load(loaded=event_hook, kind=services.event_hook_kind)

    await run_server(server, services, while_serving)

    # The listener's stop event reaches the event hook before the plugins tear down.
    assert steps.index(f"event hook got {EventType.LISTENER_STOPPED}") < steps.index(
        "teardown plugin"
    )
    # An event a plugin emits while it tears down reaches the event hooks before
    # they tear down.
    assert steps.index(f"event hook got {EventType.LISTENER_DELETED}") < steps.index(
        "teardown event hook"
    )
    assert not event_hook.subscribed_event_types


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
        services.events.register_handler(
            event_type=EventType.LISTENER_STOPPED, event_handler=hung_handler
        )
        run_async_background_task(
            services.events.trigger(event_type=EventType.LISTENER_STOPPED)
        )
        await services.extensions.load(
            loaded=_SteppedPlugin(steps), kind=services.plugin_kind
        )
        await services.extensions.load(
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

    try:
        await asyncio.wait_for(run_server(server, services, while_serving), timeout=5)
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


# Keeps `runnables` starting until shutdown has begun, and returns the states they were in
# when it did.
def _finish_starting_at_shutdown(services, runnables):
    shutdown_began = asyncio.Event()
    states = []

    def on_stop(event):
        states.extend(runnable.status.state for runnable in runnables)
        shutdown_began.set()

    async def on_started():
        await shutdown_began.wait()
        # Long enough for shutdown to get to the runnables first.
        await asyncio.sleep(0.05)

    for runnable in runnables:
        runnable.on_started = on_started
    services.events.register_handler(
        event_type=EventType.SERVER_STOPPING, event_handler=on_stop
    )
    return states


@pytest.mark.anyio
async def test_shutdown_waits_for_a_starting_plugin_then_stops_it(server):
    server, services = server
    plugin = _ParkedPlugin()
    states = _finish_starting_at_shutdown(services, [plugin])

    async def while_serving():
        await services.extensions.load(loaded=plugin, kind=services.plugin_kind)
        run_async_background_task(plugin.start())

    await run_server(server, services, while_serving)

    assert states == [State.STARTED]
    assert plugin.status.state == State.STOPPED


@pytest.mark.anyio
async def test_shutdown_waits_for_a_starting_listener_and_generator_then_stops_them(
    server,
):
    server, services = server
    runnables = []
    states = []

    async def while_serving():
        listener, generator = await _create_listener_and_generator(services)
        runnables.extend([listener, generator])
        states.append(_finish_starting_at_shutdown(services, runnables))
        run_async_background_task(
            services.listeners.start(listener_id=listener.listener_id)
        )
        run_async_background_task(
            services.agent_generators.start(
                agent_generator_id=generator.agent_generator_id
            )
        )

    await run_server(server, services, while_serving)

    assert states == [[State.STARTED, State.STARTED]]
    assert [runnable.status.state for runnable in runnables] == [
        State.STOPPED,
        State.STOPPED,
    ]


@pytest.mark.anyio
async def test_shutdown_cancels_a_start_that_hangs(tmp_path):
    server, services = _build(tmp_path, extensions=_extensions(shutdown=0.05))

    class _HangingPlugin(_ParkedPlugin):
        label = "tests.server.hanging_plugin"

        async def on_started(self):
            await asyncio.Event().wait()

    plugin = _HangingPlugin()
    starts = []

    async def while_serving():
        await services.extensions.load(loaded=plugin, kind=services.plugin_kind)
        starts.append(asyncio.create_task(plugin.start()))
        await asyncio.sleep(0)
        assert plugin.status.state == State.STARTED

    async with asyncio.timeout(5):
        await run_server(server, services, while_serving)
        with pytest.raises(PluginStartError):
            await starts[0]
    assert plugin.status.state is State.INITIALIZED


# Each limit alone is short, so an operation that used another one would take too long.
@pytest.mark.anyio
@pytest.mark.parametrize(
    ("limit", "stuck_in"),
    [("start", "on_started"), ("stop", "on_stopped"), ("cancel", "on_cancelled")],
)
async def test_operators_wait_for_extensions_as_long_as_the_config_says(
    tmp_path, monkeypatch, limit, stuck_in
):
    _, services = _build(tmp_path, extensions=_extensions(**{limit: 0.05}))
    listener, generator = await _create_listener_and_generator(services)
    plugin = _ParkedPlugin()
    await services.extensions.load(loaded=plugin, kind=services.plugin_kind)

    async def never_returns(*args):
        await asyncio.Event().wait()

    listeners, generators = (
        services.listeners,
        services.agent_generators,
    )
    plugins = services.plugins
    for runnable, runnable_id, start, operation in (
        (
            listener,
            listener.listener_id,
            listeners.start,
            getattr(listeners, limit),
        ),
        (
            generator,
            generator.agent_generator_id,
            generators.start,
            getattr(generators, limit),
        ),
        (
            plugin,
            plugin.plugin_id,
            plugins.start,
            getattr(plugins, limit),
        ),
    ):
        monkeypatch.setattr(runnable, "on_running", never_returns)
        monkeypatch.setattr(runnable, stuck_in, never_returns)
        if limit != "start":
            await start(runnable_id, blocking=True)
        async with asyncio.timeout(5):
            with pytest.raises(Exception, match=r"within 0\.05 seconds"):
                await operation(runnable_id, blocking=True)


@pytest.mark.anyio
async def test_sessions_last_as_long_as_the_config_says(tmp_path):
    _, services = _build(tmp_path, sessions=SessionsConfigModel(lifetime_hours=1.5))
    user = services.users.create(
        username="plugin", role=RoleReference(uuid.uuid4(), "OPERATOR", "")
    )

    token = user.json_web_token
    assert token.expires - token.issued_at == datetime.timedelta(minutes=90)
    services.users.delete(user_id=user.user_id)
