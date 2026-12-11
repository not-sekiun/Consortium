import asyncio
import json
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from pydantic import SecretStr

from consortium.api.models.enums import EventType, State
from consortium.extensions.plugins.persistent_agent_generators import (
    plugin as persistent_agent_generators,
)
from consortium.extensions.plugins.persistent_listeners import (
    plugin as persistent_listeners,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import ServerConfigModel
from consortium.server.server import Server
from consortium.server.server_services import build_server_services

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@dataclass(frozen=True)
class _PluginSpec:
    """What differs between the two plugins, for the tests that apply to both."""

    module: object
    file_name: str
    templates_service: str
    get_all_templates: str
    items_service: str
    get_all_items: str
    create_item: str

    def template(self, label):
        if self.module is persistent_listeners:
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
        if self.module is persistent_listeners:
            item.creating_listener_template = SimpleNamespace(label=label)
        else:
            item.creating_agent_template = SimpleNamespace(label=label)
        return item

    def entry(self, name):
        entry = {"name": name, "description": "", "parameters": {}}
        if self.module is persistent_listeners:
            entry["previously_running"] = False
        return entry


_LISTENERS = _PluginSpec(
    module=persistent_listeners,
    file_name=persistent_listeners.PERSISTENT_LISTENERS_FILE_NAME,
    templates_service="listener_templates_service",
    get_all_templates="get_all_listener_templates",
    items_service="listeners_service",
    get_all_items="get_all_listeners",
    create_item="create_listener_from_listener_template_by_listener_template_id",
)
_AGENT_GENERATORS = _PluginSpec(
    module=persistent_agent_generators,
    file_name=persistent_agent_generators.PERSISTENT_AGENT_GENERATORS_FILE_NAME,
    templates_service="agent_templates_service",
    get_all_templates="get_all_agent_templates",
    items_service="agent_generators_service",
    get_all_items="get_all_agent_generators",
    create_item="create_agent_generator_from_agent_template_by_agent_template_id",
)
both_plugins = pytest.mark.parametrize(
    "spec", [_LISTENERS, _AGENT_GENERATORS], ids=["listeners", "agent-generators"]
)


@pytest.fixture
def plugin_directory(tmp_path, monkeypatch):
    # The plugins keep their file next to their code; point both at a temporary one.
    directory = tmp_path / "plugin"
    directory.mkdir()
    monkeypatch.setattr(persistent_listeners.Plugin, "root_directory", directory)
    monkeypatch.setattr(persistent_agent_generators.Plugin, "root_directory", directory)
    return directory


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
    server._prepare_app()
    return server, services


async def _load(spec, services):
    plugin = spec.module.Plugin()
    plugin._services = services.to_extension_services()
    plugin.event_logger = MagicMock()
    await services.plugins_service.load_plugin(plugin)
    return plugin


def _log_messages(log_method):
    return " | ".join(call.args[0] for call in log_method.call_args_list)


async def _start(services):
    await services.events_service.trigger_event(event_type=EventType.START_SERVER)


async def _stop(services):
    await services.events_service.trigger_event(event_type=EventType.STOP_SERVER)


# --- Both plugins ---


@both_plugins
async def test_the_plugins_run_until_stopped_and_unsubscribe_on_teardown(
    tmp_path, plugin_directory, spec
):
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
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

    await services.plugins_service.unload_plugin_by_plugin_id(
        plugin_id=str(plugin.plugin_id)
    )

    assert subscriptions() == set()


def _patch_items(monkeypatch, services, spec, created):
    """Serves one template, records every create, and lists `created` as existing."""
    items_service = getattr(services, spec.items_service)

    def create(**kwargs):
        created.append(spec.item(kwargs["name"], "label"))
        return created[-1]

    create_item = MagicMock(side_effect=create)
    monkeypatch.setattr(items_service, spec.create_item, create_item)
    monkeypatch.setattr(items_service, spec.get_all_items, lambda: list(created))
    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        lambda: [spec.template("label")],
    )
    return create_item


async def _stop_plugin(services, plugin):
    await services.plugins_service.stop_plugin_by_plugin_id(
        plugin_id=str(plugin.plugin_id)
    )


@both_plugins
async def test_a_plugin_stopped_before_the_start_event_restores_nothing(
    tmp_path, plugin_directory, monkeypatch, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    await plugin.wait_until_started()
    await _stop_plugin(services, plugin)
    create_item = _patch_items(monkeypatch, services, spec, [])

    await _start(services)

    assert plugin.status.state == State.STOPPED
    create_item.assert_not_called()


@both_plugins
async def test_a_plugin_stopped_after_restoring_does_not_save(
    tmp_path, plugin_directory, monkeypatch, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    created = []
    create_item = _patch_items(monkeypatch, services, spec, created)

    # The restore finishes while the plugin runs, so only the stopped state can keep
    # the save from replacing the file.
    await _start(services)
    create_item.assert_called_once()
    created.append(spec.item("made later", "label"))
    await plugin.wait_until_started()
    await _stop_plugin(services, plugin)
    await _stop(services)

    assert file.read_bytes() == original
    plugin.event_logger.warning.assert_not_called()


@both_plugins
async def test_a_plugin_stopped_and_started_again_still_saves(
    tmp_path, plugin_directory, monkeypatch, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    created = []
    _patch_items(monkeypatch, services, spec, created)

    await _start(services)
    created.append(spec.item("made later", "label"))
    await plugin.wait_until_started()
    await _stop_plugin(services, plugin)
    await services.plugins_service.start_plugin_by_plugin_id(
        plugin_id=str(plugin.plugin_id)
    )
    await _stop(services)

    saved = json.loads(file.read_text())
    assert [entry["name"] for entry in saved["label"]] == ["saved", "made later"]


@both_plugins
async def test_a_plugin_that_has_not_reached_running_yet_still_restores(
    tmp_path, plugin_directory, monkeypatch, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    create_item = MagicMock(return_value=spec.item("saved", "label"))
    monkeypatch.setattr(
        getattr(services, spec.items_service), spec.create_item, create_item
    )
    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        lambda: [spec.template("label")],
    )

    # Starting returns before the run loop begins, so the server can emit the start
    # event while the plugin is still STARTED. Call the handler directly, since
    # emitting the event yields long enough for the plugin to reach RUNNING.
    restore = (
        plugin.restore_listeners
        if spec.module is persistent_listeners
        else plugin.restore_agent_generators
    )
    assert plugin.status.state == State.STARTED
    await restore()

    create_item.assert_called_once()


@both_plugins
@pytest.mark.parametrize(
    "content", [None, "", "  \n"], ids=["missing", "empty", "blank"]
)
async def test_a_missing_or_empty_file_restores_nothing(
    tmp_path, plugin_directory, spec, content
):
    file = plugin_directory / spec.file_name
    if content is not None:
        file.write_text(content)
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)

    await _start(services)

    plugin.event_logger.error.assert_not_called()
    # Restoring does not create the file.
    assert file.exists() is (content is not None)


@both_plugins
@pytest.mark.parametrize(
    "content",
    ["not json", "[]", '{"label": {}}', b"\xff\xfe"],
    ids=["invalid", "list", "no-lists", "not-utf-8"],
)
async def test_an_unreadable_file_is_left_for_the_user_to_fix(
    tmp_path, plugin_directory, monkeypatch, spec, content
):
    file = plugin_directory / spec.file_name
    if isinstance(content, bytes):
        file.write_bytes(content)
    else:
        file.write_text(content)
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    create_item = MagicMock()
    items_service = getattr(services, spec.items_service)
    monkeypatch.setattr(items_service, spec.create_item, create_item)
    monkeypatch.setattr(
        items_service, spec.get_all_items, lambda: [spec.item("new", "label")]
    )

    await _start(services)
    await _stop(services)

    create_item.assert_not_called()
    plugin.event_logger.error.assert_called_once()
    assert file.read_bytes() == original


@both_plugins
async def test_a_startup_that_fails_before_the_start_event_keeps_the_file(
    tmp_path, plugin_directory, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    original = file.read_bytes()
    server, services = _make_server(tmp_path / "data")
    await _load(spec, services)

    # As when a later plugin or the route freeze fails: the server shuts down, which
    # emits the stop event, without ever emitting the start event.
    await server._server_shutdown_procedure()

    assert file.read_bytes() == original


@both_plugins
async def test_a_bad_entry_is_logged_and_the_rest_are_restored(
    tmp_path, plugin_directory, monkeypatch, spec
):
    broken_entry = spec.entry("missing a field")
    del broken_entry["parameters"]
    (plugin_directory / spec.file_name).write_text(
        json.dumps(
            {
                "gone": [spec.entry("orphan")],
                "label": [
                    None,
                    broken_entry,
                    spec.entry("fails to be created"),
                    spec.entry("fine"),
                ],
            }
        )
    )
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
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
    assert "'gone'" in _log_messages(plugin.event_logger.warning)
    errors = _log_messages(plugin.event_logger.error)
    assert plugin.event_logger.error.call_count == 3
    assert "expected an object" in errors
    assert "has no parameters" in errors
    assert "cannot create" in errors


@both_plugins
@pytest.mark.parametrize("failure", ["unserialisable", "write-error"])
async def test_a_failed_save_keeps_the_previous_file(
    tmp_path, plugin_directory, monkeypatch, spec, failure
):
    file = plugin_directory / spec.file_name
    file.write_text('{"previous": []}')
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)
    parameters = {"value": object()} if failure == "unserialisable" else {}
    monkeypatch.setattr(
        getattr(services, spec.items_service),
        spec.get_all_items,
        lambda: [spec.item("item", "label", parameters=parameters)],
    )
    if failure == "write-error":

        def failing_write(path, data):
            raise OSError("disk full")

        monkeypatch.setattr(spec.module, "atomic_write_bytes", failing_write)

    await _start(services)
    await _stop(services)

    plugin.event_logger.error.assert_called_once()
    assert file.read_text() == '{"previous": []}'


@both_plugins
async def test_a_failing_template_lookup_restores_nothing_and_keeps_the_file(
    tmp_path, plugin_directory, monkeypatch, spec
):
    file = plugin_directory / spec.file_name
    file.write_text(json.dumps({"label": [spec.entry("saved")]}))
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(spec, services)

    def failing_lookup():
        raise RuntimeError("templates unavailable")

    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        failing_lookup,
    )

    # Raises nothing, so the server start goes on.
    await _start(services)
    await _stop(services)

    assert "templates unavailable" in _log_messages(plugin.event_logger.error)
    assert file.read_bytes() == original


# --- Listeners ---


async def test_an_invalid_previously_running_creates_nothing(
    tmp_path, plugin_directory, monkeypatch
):
    missing = _LISTENERS.entry("missing")
    del missing["previously_running"]
    not_a_bool = _LISTENERS.entry("not a bool")
    not_a_bool["previously_running"] = "false"
    (plugin_directory / _LISTENERS.file_name).write_text(
        json.dumps({"http": [missing, not_a_bool]})
    )
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(_LISTENERS, services)
    create_listener = MagicMock()
    monkeypatch.setattr(
        services.listener_templates_service,
        "get_all_listener_templates",
        lambda: [_LISTENERS.template("http")],
    )
    monkeypatch.setattr(
        services.listeners_service,
        "create_listener_from_listener_template_by_listener_template_id",
        create_listener,
    )

    await _start(services)

    create_listener.assert_not_called()
    errors = _log_messages(plugin.event_logger.error)
    assert "has no previously_running" in errors
    assert "must be true or false" in errors


async def test_a_restore_cut_short_keeps_the_file(
    tmp_path, plugin_directory, monkeypatch
):
    entries = [_LISTENERS.entry("first"), _LISTENERS.entry("second")]
    entries[0]["previously_running"] = True
    file = plugin_directory / _LISTENERS.file_name
    file.write_text(json.dumps({"http": entries}))
    original = file.read_bytes()
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(_LISTENERS, services)
    created = []

    def create_listener(**kwargs):
        created.append(_LISTENERS.item(kwargs["name"], "http", State.RUNNING))
        return created[-1]

    async def cancelled_start(listener_id):
        # As when the server is stopped while it is still starting.
        raise asyncio.CancelledError

    monkeypatch.setattr(
        services.listener_templates_service,
        "get_all_listener_templates",
        lambda: [_LISTENERS.template("http")],
    )
    monkeypatch.setattr(
        services.listeners_service,
        "create_listener_from_listener_template_by_listener_template_id",
        create_listener,
    )
    monkeypatch.setattr(
        services.listeners_service, "start_listener_by_listener_id", cancelled_start
    )
    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: created
    )

    with pytest.raises(asyncio.CancelledError):
        await plugin.restore_listeners()
    await _stop(services)

    # Only the first listener was restored; saving it alone would lose the second.
    assert len(created) == 1
    assert file.read_bytes() == original


async def test_running_listeners_are_started_again_after_a_restart(
    tmp_path, plugin_directory, monkeypatch
):
    # First run: one running and one stopped listener when the server shuts down.
    server, services = _make_server(tmp_path / "first")
    await _load(_LISTENERS, services)
    await _start(services)
    running = _LISTENERS.item("running", "http", State.RUNNING)
    stopped = _LISTENERS.item("stopped", "http", State.STOPPED)

    async def stop_listener(listener_id, blocking):
        # The server stops listeners after the stop event; the plugin must have saved
        # them as running before this happens.
        running.status.state = State.STOPPED

    monkeypatch.setattr(
        services.listeners_service, "get_all_listeners", lambda: [running, stopped]
    )
    monkeypatch.setattr(
        services.listeners_service, "stop_listener_by_listener_id", stop_listener
    )
    await server._server_shutdown_procedure()

    saved = json.loads((plugin_directory / _LISTENERS.file_name).read_text())
    assert [entry["previously_running"] for entry in saved["http"]] == [True, False]

    # Second run: both are created again from the template, and only the one that
    # was running is started.
    server, services = _make_server(tmp_path / "second")
    plugin = await _load(_LISTENERS, services)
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
    plugin.event_logger.error.assert_not_called()


async def test_a_listener_that_fails_to_start_stays_created(
    tmp_path, plugin_directory, monkeypatch
):
    entries = [_LISTENERS.entry("fails to start"), _LISTENERS.entry("starts")]
    for entry in entries:
        entry["previously_running"] = True
    (plugin_directory / _LISTENERS.file_name).write_text(json.dumps({"http": entries}))
    _, services = _make_server(tmp_path / "data")
    plugin = await _load(_LISTENERS, services)
    created = {}

    def create_listener(**kwargs):
        created[kwargs["name"]] = _LISTENERS.item(kwargs["name"], "http")
        return created[kwargs["name"]]

    started = []

    async def start_listener(listener_id):
        if listener_id == str(created["fails to start"].listener_id):
            raise OSError("port in use")
        started.append(listener_id)

    monkeypatch.setattr(
        services.listener_templates_service,
        "get_all_listener_templates",
        lambda: [_LISTENERS.template("http")],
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

    assert list(created) == ["fails to start", "starts"]
    assert started == [str(created["starts"].listener_id)]
    plugin.event_logger.error.assert_called_once()
    assert "but failed to start it" in _log_messages(plugin.event_logger.error)


# --- Agent generators ---


async def test_agent_generators_are_created_again_after_a_restart(
    tmp_path, plugin_directory, monkeypatch
):
    server, services = _make_server(tmp_path / "first")
    await _load(_AGENT_GENERATORS, services)
    await _start(services)
    agent_generator = _AGENT_GENERATORS.item(
        "windows-http", "http_agent", parameters={"callback_host": "10.0.0.1"}
    )
    monkeypatch.setattr(
        services.agent_generators_service,
        "get_all_agent_generators",
        lambda: [agent_generator],
    )
    await server._server_shutdown_procedure()

    _, services = _make_server(tmp_path / "second")
    plugin = await _load(_AGENT_GENERATORS, services)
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
    plugin.event_logger.error.assert_not_called()
