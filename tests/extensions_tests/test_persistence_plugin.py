import asyncio
import json
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr

from consortium.api.models.enums import EventLogEntryType, EventType, State
from consortium.extensions.plugins.persistence import plugin as persistence
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@dataclass(frozen=True)
class _KindSpec:
    """What differs between listeners and agent generators, for the shared tests."""

    key: str
    templates_service: str
    get_all_templates: str
    items_service: str
    get_all_items: str
    create_item: str

    @property
    def is_listeners(self):
        return self.key == "listeners"

    def template(self, label):
        if self.is_listeners:
            return SimpleNamespace(label=label, listener_template_id=uuid.uuid4())
        return SimpleNamespace(label=label, agent_template_id=uuid.uuid4())

    def item(self, name, label, state=State.STOPPED, parameters=None):
        item = SimpleNamespace(
            listener_id=uuid.uuid4(),
            name=name,
            description=f"{name} description",
            parameters={"port": 8080} if parameters is None else parameters,
            status=SimpleNamespace(state=state),
        )
        if self.is_listeners:
            item.creating_listener_template = SimpleNamespace(label=label)
        else:
            item.creating_agent_template = SimpleNamespace(label=label)
        return item

    def entry(self, name):
        entry = {"name": name, "description": "", "parameters": {}}
        if self.is_listeners:
            entry["previously_running"] = False
        return entry


_LISTENERS = _KindSpec(
    key="listeners",
    templates_service="listener_templates_service",
    get_all_templates="get_all_listener_templates",
    items_service="listeners_service",
    get_all_items="get_all_listeners",
    create_item="create_listener_from_listener_template_by_listener_template_id",
)
_AGENT_GENERATORS = _KindSpec(
    key="agent_generators",
    templates_service="agent_templates_service",
    get_all_templates="get_all_agent_templates",
    items_service="agent_generators_service",
    get_all_items="get_all_agent_generators",
    create_item="create_agent_generator_from_agent_template_by_agent_template_id",
)
_KINDS = (_LISTENERS, _AGENT_GENERATORS)
both_kinds = pytest.mark.parametrize(
    "spec", _KINDS, ids=["listeners", "agent-generators"]
)


def _other(spec):
    return _AGENT_GENERATORS if spec is _LISTENERS else _LISTENERS


@pytest.fixture
def plugin_directory(tmp_path, monkeypatch):
    # The plugin keeps its file next to its code; point it at a temporary one.
    directory = tmp_path / "plugin"
    directory.mkdir()
    monkeypatch.setattr(persistence.Plugin, "root_directory", directory)
    return directory


@pytest.fixture
def file(plugin_directory):
    return plugin_directory / persistence.PERSISTENCE_FILE_NAME


def _make_server(data_directory):
    services = build_server_services(
        server_config=ServerConfigModel(local_host="127.0.0.1", local_port=0),
        logging_config=LoggingConfigModel(),
        server_data_directory=data_directory,
    )
    server = Server(
        services=services,
        in_memory_admin_username="root",
        in_memory_admin_password=SecretStr("root-secret"),
    )
    return server, services


async def _load(services):
    plugin = persistence.Plugin()
    await services.extensions_service.load_extension(
        loaded=plugin, kind=services.plugin_kind
    )
    return plugin


async def _run_server(
    monkeypatch, server, services, while_serving=None, fail_startup=False
):
    """Runs the whole server lifecycle with the persistence plugin as its only extension.

    Serving is replaced by `while_serving`, so the server shuts down once it returns.
    With `fail_startup`, loading the extensions fails after the plugin is loaded, as
    when a later plugin fails to start.
    """

    async def load_framework_extensions(**kwargs):
        await _load(services)
        if fail_startup:
            raise RuntimeError("a later extension failed to start")

    async def serve():
        if while_serving is not None:
            await while_serving()

    monkeypatch.setattr(
        services.extensions_service,
        "load_framework_extensions",
        load_framework_extensions,
    )
    monkeypatch.setattr(services.app_service, "serve", serve)
    await server.start_server()


def _reported(plugin, entry_type):
    """The messages of the plugin's event log entries of `entry_type`."""
    return [
        entry.message
        for entry in plugin.event_logger.get_events(limit=1000)
        if entry.event_type == entry_type
    ]


async def _run_start_handler(services):
    # Calls what the plugin registered for the start event without emitting it:
    # emitting yields long enough for the plugin to reach RUNNING.
    (handler,) = services.events_service.get_registered_event_handlers_from_event_type(
        event_type=EventType.START_SERVER
    )
    await handler(None)


async def _start(services):
    await services.events_service.trigger_event(event_type=EventType.START_SERVER)


async def _stop(services):
    await services.events_service.trigger_event(event_type=EventType.STOP_SERVER)


async def _stop_plugin(services, plugin):
    await plugin.wait_until_started()
    await services.plugins_service.stop_plugin_by_plugin_id(
        plugin_id=str(plugin.plugin_id)
    )


def _patch_items(monkeypatch, services, spec, created, label="label"):
    """Serves one template, records every create, and lists `created` as existing."""
    items_service = getattr(services, spec.items_service)

    def create(**kwargs):
        created.append(spec.item(kwargs["name"], label))
        return created[-1]

    create_item = MagicMock(side_effect=create)
    monkeypatch.setattr(items_service, spec.create_item, create_item)
    monkeypatch.setattr(items_service, spec.get_all_items, lambda: list(created))
    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        lambda: [spec.template(label)],
    )
    return create_item


# --- Lifecycle ---


async def test_the_plugin_runs_until_stopped_and_unsubscribes_on_teardown(
    tmp_path, plugin_directory
):
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    events_service = services.events_service

    def subscriptions():
        return {
            event_type
            for event_type in (EventType.START_SERVER, EventType.STOP_SERVER)
            if events_service.get_registered_event_handlers_from_event_type(
                event_type=event_type
            )
        }

    await plugin.wait_until_started()
    assert plugin.status.state == State.RUNNING
    assert subscriptions() == {EventType.START_SERVER, EventType.STOP_SERVER}

    await services.extensions_service.unload_extension(label=plugin.label)

    assert subscriptions() == set()


@both_kinds
async def test_a_plugin_stopped_before_the_start_event_restores_nothing(
    tmp_path, file, monkeypatch, spec
):
    file.write_text(json.dumps({spec.key: {"label": [spec.entry("saved")]}}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    await _stop_plugin(services, plugin)
    create_item = _patch_items(monkeypatch, services, spec, [])

    await _start(services)

    assert plugin.status.state == State.STOPPED
    create_item.assert_not_called()


@both_kinds
async def test_a_plugin_stopped_after_restoring_does_not_save(
    tmp_path, file, monkeypatch, spec
):
    file.write_text(json.dumps({spec.key: {"label": [spec.entry("saved")]}}))
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    created = []
    create_item = _patch_items(monkeypatch, services, spec, created)

    # The restore finishes while the plugin runs, so only the stopped state can keep
    # the save from replacing the file.
    await _start(services)
    create_item.assert_called_once()
    created.append(spec.item("made later", "label"))
    await _stop_plugin(services, plugin)
    await _stop(services)

    assert file.read_bytes() == original
    assert _reported(plugin, EventLogEntryType.WARNING) == []


@both_kinds
async def test_a_plugin_stopped_and_started_again_still_saves(
    tmp_path, file, monkeypatch, spec
):
    file.write_text(json.dumps({spec.key: {"label": [spec.entry("saved")]}}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    created = []
    _patch_items(monkeypatch, services, spec, created)

    await _start(services)
    created.append(spec.item("made later", "label"))
    await _stop_plugin(services, plugin)
    await services.plugins_service.start_plugin_by_plugin_id(
        plugin_id=str(plugin.plugin_id)
    )
    await _stop(services)

    saved = json.loads(file.read_text())
    assert [entry["name"] for entry in saved[spec.key]["label"]] == [
        "saved",
        "made later",
    ]


@both_kinds
async def test_a_plugin_that_has_not_reached_running_yet_still_restores(
    tmp_path, file, monkeypatch, spec
):
    file.write_text(json.dumps({spec.key: {"label": [spec.entry("saved")]}}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    create_item = _patch_items(monkeypatch, services, spec, [])

    # Starting returns before the run loop begins, so the server can emit the start
    # event while the plugin is still STARTED.
    assert plugin.status.state == State.STARTED
    await _run_start_handler(services)

    create_item.assert_called_once()


# --- The file ---


@pytest.mark.parametrize(
    "content",
    [None, "", "  \n", "{}", '{"listeners": {}}'],
    ids=["missing", "empty", "blank", "no-sections", "empty-section"],
)
async def test_a_missing_or_empty_file_restores_nothing(
    tmp_path, file, monkeypatch, content
):
    if content is not None:
        file.write_text(content)
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    create_items = [_patch_items(monkeypatch, services, spec, []) for spec in _KINDS]

    def failing_lookup():
        raise RuntimeError("templates unavailable")

    # With nothing to restore the templates are not looked up, so a failing lookup is
    # never reported.
    for spec in _KINDS:
        monkeypatch.setattr(
            getattr(services, spec.templates_service),
            spec.get_all_templates,
            failing_lookup,
        )

    await _start(services)

    for create_item in create_items:
        create_item.assert_not_called()
    assert _reported(plugin, EventLogEntryType.ERROR) == []
    # Restoring does not create the file.
    assert file.exists() is (content is not None)


_VALID_LISTENERS = json.dumps({"label": [_LISTENERS.entry("valid")]})


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"listeners": []}',
        # A valid listeners section with them, so a partial restore would show.
        '{"listeners": ' + _VALID_LISTENERS + ', "agent_generators": {"label": {}}}',
        '{"listeners": ' + _VALID_LISTENERS + ', "agent_generator": {}}',
        b"\xff\xfe",
    ],
    ids=[
        "invalid",
        "list",
        "section-not-object",
        "no-lists",
        "unknown-section",
        "not-utf-8",
    ],
)
async def test_an_unreadable_file_is_left_for_the_user_to_fix(
    tmp_path, file, monkeypatch, content
):
    if isinstance(content, bytes):
        file.write_bytes(content)
    else:
        file.write_text(content)
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    create_items = [
        _patch_items(monkeypatch, services, spec, [spec.item("live", "label")])
        for spec in _KINDS
    ]

    await _start(services)
    await _stop(services)

    for create_item in create_items:
        create_item.assert_not_called()
    assert len(_reported(plugin, EventLogEntryType.ERROR)) == 1
    assert file.read_bytes() == original


async def test_a_startup_that_fails_before_the_start_event_keeps_the_file(
    tmp_path, file, monkeypatch
):
    file.write_text(
        json.dumps({spec.key: {"label": [spec.entry("saved")]} for spec in _KINDS})
    )
    original = file.read_bytes()
    server, services = _make_server(tmp_path / "data")

    # The server shuts down, which emits the stop event, without ever emitting the
    # start event.
    with pytest.raises(RuntimeError):
        await _run_server(monkeypatch, server, services, fail_startup=True)

    assert file.read_bytes() == original


@pytest.mark.parametrize("failure", ["unserialisable", "write-error"])
async def test_a_failed_save_keeps_the_previous_file(
    tmp_path, file, monkeypatch, failure
):
    previous = '{"listeners": {"previous": []}}'
    file.write_text(previous)
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    parameters = {"value": object()} if failure == "unserialisable" else {}
    monkeypatch.setattr(
        services.listeners_service,
        "get_all_listeners",
        lambda: [_LISTENERS.item("item", "label", parameters=parameters)],
    )
    if failure == "write-error":

        def failing_write(path, data):
            raise OSError("disk full")

        monkeypatch.setattr(persistence, "atomic_write_bytes", failing_write)

    await _start(services)
    await _stop(services)

    assert len(_reported(plugin, EventLogEntryType.ERROR)) == 1
    assert file.read_text() == previous


async def test_both_kinds_are_restored_from_one_file_listeners_first(
    tmp_path, file, monkeypatch
):
    file.write_text(
        json.dumps(
            {
                "agent_generators": {"label": [_AGENT_GENERATORS.entry("generator")]},
                "listeners": {"label": [_LISTENERS.entry("listener")]},
            }
        )
    )
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    created = []
    for spec in _KINDS:
        _patch_items(monkeypatch, services, spec, created)

    await _start(services)

    assert [item.name for item in created] == ["listener", "generator"]
    assert _reported(plugin, EventLogEntryType.ERROR) == []


# --- Entries ---


@both_kinds
async def test_a_bad_entry_is_logged_and_the_rest_are_restored(
    tmp_path, file, monkeypatch, spec
):
    broken_entry = spec.entry("missing a field")
    del broken_entry["parameters"]
    file.write_text(
        json.dumps(
            {
                spec.key: {
                    "gone": [spec.entry("orphan")],
                    "label": [
                        None,
                        broken_entry,
                        spec.entry("fails to be created"),
                        spec.entry("fine"),
                    ],
                }
            }
        )
    )
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    created = []

    def create_item(**kwargs):
        if kwargs["name"] == "fails to be created":
            raise RuntimeError("cannot create")
        created.append(kwargs["name"])
        return spec.item(kwargs["name"], "label")

    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        lambda: [spec.template("label")],
    )
    monkeypatch.setattr(
        getattr(services, spec.items_service), spec.create_item, create_item
    )

    # Raises nothing, so the server start goes on.
    await _start(services)

    assert created == ["fine"]
    # The unknown label is reported once, and each of the three bad entries once.
    (warning,) = _reported(plugin, EventLogEntryType.WARNING)
    assert "'gone'" in warning
    errors = _reported(plugin, EventLogEntryType.ERROR)
    assert len(errors) == 3
    assert any("cannot create" in error for error in errors)


@both_kinds
async def test_a_failing_template_lookup_keeps_its_section_and_restores_the_other(
    tmp_path, file, monkeypatch, spec
):
    other = _other(spec)
    file.write_text(
        json.dumps(
            {
                spec.key: {"label": [spec.entry("kept")]},
                other.key: {"label": [other.entry("restored")]},
            }
        )
    )
    saved_section = json.loads(file.read_text())[spec.key]
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    failing_kind_created = [spec.item("live", "label")]
    create_failing_kind = _patch_items(
        monkeypatch, services, spec, failing_kind_created
    )
    other_created = []
    _patch_items(monkeypatch, services, other, other_created)

    def failing_lookup():
        raise RuntimeError("templates unavailable")

    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        failing_lookup,
    )

    # Raises nothing, so the server start goes on.
    await _start(services)
    other_created.append(other.item("made later", "label"))
    await _stop(services)

    create_failing_kind.assert_not_called()
    assert [item.name for item in other_created] == ["restored", "made later"]
    (error,) = _reported(plugin, EventLogEntryType.ERROR)
    assert "templates unavailable" in error
    saved = json.loads(file.read_text())
    # The section that could not be restored is written back as it was, not replaced
    # by what exists now.
    assert saved[spec.key] == saved_section
    # The other section is saved from what exists now.
    assert [entry["name"] for entry in saved[other.key]["label"]] == [
        "restored",
        "made later",
    ]


# --- Listeners ---


async def test_an_invalid_previously_running_creates_nothing(
    tmp_path, file, monkeypatch
):
    missing = _LISTENERS.entry("missing")
    del missing["previously_running"]
    not_a_bool = _LISTENERS.entry("not a bool")
    not_a_bool["previously_running"] = "false"
    file.write_text(json.dumps({"listeners": {"label": [missing, not_a_bool]}}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    create_listener = _patch_items(monkeypatch, services, _LISTENERS, [])

    await _start(services)

    create_listener.assert_not_called()
    # Each bad entry is reported.
    assert len(_reported(plugin, EventLogEntryType.ERROR)) == 2


async def test_a_restore_cut_short_keeps_the_file(tmp_path, file, monkeypatch):
    entries = [_LISTENERS.entry("first"), _LISTENERS.entry("second")]
    entries[0]["previously_running"] = True
    file.write_text(json.dumps({"listeners": {"label": entries}}))
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    await _load(services)
    created = []
    _patch_items(monkeypatch, services, _LISTENERS, created)

    async def cancelled_start(listener_id):
        # As when the server is stopped while it is still starting.
        raise asyncio.CancelledError

    monkeypatch.setattr(
        services.listeners_service, "start_listener_by_listener_id", cancelled_start
    )

    with pytest.raises(asyncio.CancelledError):
        await _run_start_handler(services)
    await _stop(services)

    # Only the first listener was restored; saving it alone would lose the second.
    assert len(created) == 1
    assert file.read_bytes() == original


async def test_running_listeners_are_started_again_after_a_restart(
    tmp_path, file, monkeypatch
):
    # First run: one running and one stopped listener when the server shuts down.
    server, services = _make_server(tmp_path / "first")
    running = _LISTENERS.item("running", "http", State.RUNNING)
    stopped = _LISTENERS.item("stopped", "http", State.STOPPED)

    async def stop_listener(listener_id, blocking):
        # The server stops listeners after the stop event; the plugin must have saved
        # them as running before this happens.
        running.status.state = State.STOPPED

    async def while_serving():
        monkeypatch.setattr(
            services.listeners_service,
            "get_all_listeners",
            lambda: [running, stopped],
        )
        monkeypatch.setattr(
            services.listeners_service, "stop_listener_by_listener_id", stop_listener
        )

    await _run_server(monkeypatch, server, services, while_serving)

    saved = json.loads(file.read_text())
    assert [entry["previously_running"] for entry in saved["listeners"]["http"]] == [
        True,
        False,
    ]

    # Second run: both are created again from the template, and only the one that
    # was running is started.
    server, services = _make_server(tmp_path / "second")
    plugin = await _load(services)
    template = _LISTENERS.template("http")
    created = {}

    def create_listener(listener_template_id, parameters, name, description):
        assert (listener_template_id, description, parameters) == (
            str(template.listener_template_id),
            f"{name} description",
            {"port": 8080},
        )
        created[name] = _LISTENERS.item(name, "http", State.INITIALIZED, parameters)
        return created[name]

    start_listener = AsyncMock()
    monkeypatch.setattr(
        services.listener_templates_service,
        "get_all_listener_templates",
        lambda: [template],
    )
    monkeypatch.setattr(
        services.listeners_service,
        "create_listener_from_listener_template_by_listener_template_id",
        create_listener,
    )
    monkeypatch.setattr(
        services.listeners_service, "start_listener_by_listener_id", start_listener
    )
    await _start(services)

    assert list(created) == ["running", "stopped"]
    start_listener.assert_awaited_once_with(
        listener_id=str(created["running"].listener_id)
    )
    assert _reported(plugin, EventLogEntryType.ERROR) == []


async def test_a_listener_that_fails_to_start_stays_created(
    tmp_path, file, monkeypatch
):
    entries = [_LISTENERS.entry("fails to start"), _LISTENERS.entry("starts")]
    for entry in entries:
        entry["previously_running"] = True
    file.write_text(json.dumps({"listeners": {"label": entries}}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(services)
    created = []
    _patch_items(monkeypatch, services, _LISTENERS, created)
    started = []

    async def start_listener(listener_id):
        if listener_id == str(created[0].listener_id):
            raise OSError("port in use")
        started.append(listener_id)

    monkeypatch.setattr(
        services.listeners_service, "start_listener_by_listener_id", start_listener
    )

    await _start(services)

    assert [listener.name for listener in created] == ["fails to start", "starts"]
    assert started == [str(created[1].listener_id)]
    (error,) = _reported(plugin, EventLogEntryType.ERROR)
    assert "port in use" in error


# --- Agent generators ---


async def test_agent_generators_are_created_again_after_a_restart(
    tmp_path, file, monkeypatch
):
    server, services = _make_server(tmp_path / "first")
    agent_generator = _AGENT_GENERATORS.item(
        "windows-http", "http_agent", parameters={"callback_host": "10.0.0.1"}
    )

    async def while_serving():
        monkeypatch.setattr(
            services.agent_generators_service,
            "get_all_agent_generators",
            lambda: [agent_generator],
        )

    await _run_server(monkeypatch, server, services, while_serving)

    _, services = _make_server(tmp_path / "second")
    plugin = await _load(services)
    template = _AGENT_GENERATORS.template("http_agent")
    create_agent_generator = MagicMock(
        side_effect=lambda **kwargs: SimpleNamespace(name=kwargs["name"])
    )
    monkeypatch.setattr(
        services.agent_templates_service,
        "get_all_agent_templates",
        lambda: [template],
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "create_agent_generator_from_agent_template_by_agent_template_id",
        create_agent_generator,
    )
    await _start(services)

    create_agent_generator.assert_called_once_with(
        agent_template_id=str(template.agent_template_id),
        parameters={"callback_host": "10.0.0.1"},
        name="windows-http",
        description="windows-http description",
    )
    assert _reported(plugin, EventLogEntryType.ERROR) == []
