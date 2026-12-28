import asyncio
import json
import pathlib
import re
import shutil
import uuid
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from consortium.api.models.enums import EventLogEntryType, EventType, State
from consortium.extensions.plugins.persistence import plugin as persistence
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginSetupError,
)
from consortium.server.models.logging_models import LoggingConfigModel
from consortium.server.models.server_models import (
    DatabaseConfigModel,
    ServerConfigModel,
)
from consortium.server.server import Server
from consortium.server.server_services import build_server_services
from tests.extensions_tests.conftest import reported
from tests.server_helpers import run_server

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
            agent_generator_id=uuid.uuid4(),
            name=name,
            description=f"{name} description",
            parameters={"port": 8080} if parameters is None else parameters,
            status=SimpleNamespace(state=state),
            # What the server reads when it stops one: its run ends as soon as it is stopped.
            _runtime_loop_task=None,
            wait_until_stopped=AsyncMock(),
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
    templates_service="listener_templates",
    get_all_templates="get_all",
    items_service="listeners",
    get_all_items="get_all",
    create_item="create",
)
_AGENT_GENERATORS = _KindSpec(
    key="agent_generators",
    templates_service="agent_templates",
    get_all_templates="get_all",
    items_service="agent_generators",
    get_all_items="get_all",
    create_item="create",
)
_KINDS = (_LISTENERS, _AGENT_GENERATORS)
both_kinds = pytest.mark.parametrize(
    "spec", _KINDS, ids=["listeners", "agent-generators"]
)


def _other(spec):
    return _AGENT_GENERATORS if spec is _LISTENERS else _LISTENERS


@pytest.fixture(autouse=True)
def config_file(tmp_path, monkeypatch):
    """The shipped config, copied so that a test can change it."""
    directory = tmp_path / "plugin"
    directory.mkdir()
    shipped = pathlib.Path(persistence.__file__).parent / persistence.CONFIG_FILE_NAME
    monkeypatch.setattr(persistence.Plugin, "root_directory", directory)
    return pathlib.Path(shutil.copy(shipped, directory))


@pytest.fixture
async def make_server(tmp_path):
    """Builds servers that share one database file, as restarts of one server do."""
    made = []

    async def make():
        services = build_server_services(
            server_config=ServerConfigModel(
                local_host="127.0.0.1",
                local_port=0,
                database=DatabaseConfigModel(
                    url=f"sqlite+aiosqlite:///{(tmp_path / 'consortium.db').as_posix()}"
                ),
            ),
            logging_config=LoggingConfigModel(),
            log_color=False,
            server_data_directory=tmp_path / "data",
        )
        await services.database.start()
        made.append(services)
        return Server(services=services), services

    yield make
    for services in made:
        await services.database.stop()


def _store(services):
    return services.extension_store.for_extension(
        extension_label=persistence.Plugin.label
    )


async def _put_saved(services, saved):
    for key, value in saved.items():
        await _store(services).put(
            collection=persistence.SAVED_COLLECTION, key=key, value=value
        )


async def _get_saved(services):
    return await _store(services).get_all(collection=persistence.SAVED_COLLECTION)


def _names(section):
    return {
        label: [entry["name"] for entry in entries]
        for label, entries in section.items()
    }


async def _load(services):
    plugin = persistence.Plugin()
    await services.extensions.load(loaded=plugin, kind=services.plugin_kind)
    return plugin


async def _run_server(
    monkeypatch, server, services, while_serving=None, fail_startup=False
):
    """Runs the whole server lifecycle with the persistence plugin as its only extension.

    The server shuts down once `while_serving` returns. With `fail_startup`, loading the extensions fails after the plugin is loaded, as
    when a later plugin fails to start.
    """

    async def load_all(**kwargs):
        await _load(services)
        if fail_startup:
            raise RuntimeError("a later extension failed to start")

    monkeypatch.setattr(
        services.extensions,
        "load_all",
        load_all,
    )
    await run_server(server, services, while_serving)


async def _run_start_handler(services):
    # Calls what the plugin registered for the start event without emitting it:
    # emitting yields long enough for the plugin to reach RUNNING.
    (handler,) = services.events.get_handlers(event_type=EventType.SERVER_STARTED)
    await handler(None)


async def _start(services):
    await services.events.trigger(event_type=EventType.SERVER_STARTED)


async def _stop(services):
    await services.events.trigger(event_type=EventType.SERVER_STOPPING)


async def _stop_plugin(services, plugin):
    await plugin.wait_until_started()
    await services.plugins.stop(plugin_id=str(plugin.plugin_id))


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
    make_server,
):
    _, services = await make_server()
    plugin = await _load(services)
    events_service = services.events

    def subscriptions():
        return {
            event_type
            for event_type in (EventType.SERVER_STARTED, EventType.SERVER_STOPPING)
            if events_service.get_handlers(event_type=event_type)
        }

    await plugin.wait_until_started()
    assert plugin.status.state == State.RUNNING
    assert subscriptions() == {EventType.SERVER_STARTED, EventType.SERVER_STOPPING}

    await services.extensions.unload(label=plugin.label)

    assert subscriptions() == set()


@both_kinds
async def test_a_plugin_stopped_before_the_start_event_restores_nothing(
    make_server, monkeypatch, spec
):
    _, services = await make_server()
    await _put_saved(services, {spec.key: {"label": [spec.entry("saved")]}})
    plugin = await _load(services)
    await _stop_plugin(services, plugin)
    create_item = _patch_items(monkeypatch, services, spec, [])

    await _start(services)

    assert plugin.status.state == State.STOPPED
    create_item.assert_not_called()


@both_kinds
async def test_a_plugin_stopped_after_restoring_does_not_save(
    make_server, monkeypatch, spec
):
    _, services = await make_server()
    original = {spec.key: {"label": [spec.entry("saved")]}}
    await _put_saved(services, original)
    plugin = await _load(services)
    created = []
    create_item = _patch_items(monkeypatch, services, spec, created)

    # The restore finishes while the plugin runs, so only the stopped state can keep
    # the save from replacing what was saved.
    await _start(services)
    create_item.assert_called_once()
    created.append(spec.item("made later", "label"))
    await _stop_plugin(services, plugin)
    await _stop(services)

    assert await _get_saved(services) == original
    assert await reported(plugin, EventLogEntryType.WARNING) == []


@both_kinds
async def test_a_plugin_stopped_and_started_again_still_saves(
    make_server, monkeypatch, spec
):
    _, services = await make_server()
    await _put_saved(services, {spec.key: {"label": [spec.entry("saved")]}})
    plugin = await _load(services)
    created = []
    _patch_items(monkeypatch, services, spec, created)

    await _start(services)
    created.append(spec.item("made later", "label"))
    await _stop_plugin(services, plugin)
    await services.plugins.start(plugin_id=str(plugin.plugin_id))
    await _stop(services)

    saved = await _get_saved(services)
    assert _names(saved[spec.key]) == {"label": ["saved", "made later"]}


@both_kinds
async def test_a_plugin_that_has_not_reached_running_yet_still_restores(
    make_server, monkeypatch, spec
):
    _, services = await make_server()
    await _put_saved(services, {spec.key: {"label": [spec.entry("saved")]}})
    plugin = await _load(services)
    create_item = _patch_items(monkeypatch, services, spec, [])

    # Starting returns before the run loop begins, so the server can emit the start
    # event while the plugin is still STARTED.
    assert plugin.status.state == State.STARTED
    await _run_start_handler(services)

    create_item.assert_called_once()


# --- What is saved ---


async def test_with_nothing_saved_nothing_is_restored(make_server, monkeypatch):
    _, services = await make_server()
    plugin = await _load(services)
    create_items = [_patch_items(monkeypatch, services, spec, []) for spec in _KINDS]

    await _start(services)

    for create_item in create_items:
        create_item.assert_not_called()
    assert await reported(plugin, EventLogEntryType.ERROR) == []


async def test_a_startup_that_fails_before_the_start_event_keeps_what_was_saved(
    make_server, monkeypatch
):
    server, services = await make_server()
    original = {spec.key: {"label": [spec.entry("saved")]} for spec in _KINDS}
    await _put_saved(services, original)

    # The server shuts down, which emits the stop event, without ever emitting the
    # start event.
    with pytest.raises(RuntimeError):
        await _run_server(monkeypatch, server, services, fail_startup=True)

    _, services = await make_server()
    assert await _get_saved(services) == original


async def test_a_kind_that_fails_to_save_keeps_what_was_saved(make_server, monkeypatch):
    _, services = await make_server()
    await _put_saved(services, {"listeners": {"previous": []}})
    plugin = await _load(services)
    await _start(services)
    _patch_items(
        monkeypatch,
        services,
        _LISTENERS,
        [_LISTENERS.item("item", "label", parameters={"value": object()})],
    )
    _patch_items(
        monkeypatch,
        services,
        _AGENT_GENERATORS,
        [_AGENT_GENERATORS.item("saved", "label")],
    )
    await _stop(services)

    assert len(await reported(plugin, EventLogEntryType.ERROR)) == 1
    saved = await _get_saved(services)
    assert saved["listeners"] == {"previous": []}
    assert _names(saved["agent_generators"]) == {"label": ["saved"]}


async def test_listeners_are_restored_before_agent_generators(make_server, monkeypatch):
    _, services = await make_server()
    await _put_saved(
        services,
        {
            "agent_generators": {"label": [_AGENT_GENERATORS.entry("generator")]},
            "listeners": {"label": [_LISTENERS.entry("listener")]},
        },
    )
    plugin = await _load(services)
    created = []
    for spec in _KINDS:
        _patch_items(monkeypatch, services, spec, created)

    await _start(services)

    assert [item.name for item in created] == ["listener", "generator"]
    assert await reported(plugin, EventLogEntryType.ERROR) == []


# --- The config ---


@both_kinds
@pytest.mark.parametrize(
    ("config", "persisted"),
    [
        ({"persist": False}, []),
        ({"labels": {"one": {"persist": False}}}, ["two"]),
        ({"persist": False, "labels": {"one": {"persist": True}}}, ["one"]),
    ],
    ids=["kind-excluded", "label-excluded", "label-included"],
)
async def test_the_config_chooses_what_is_saved_and_restored(
    make_server, config_file, monkeypatch, spec, config, persisted
):
    config_file.write_text(json.dumps({spec.key: config}))
    _, services = await make_server()
    # As saved before the config was changed.
    await _put_saved(
        services, {spec.key: {label: [spec.entry(label)] for label in ("one", "two")}}
    )
    await _load(services)
    create_item = _patch_items(monkeypatch, services, spec, [])
    monkeypatch.setattr(
        getattr(services, spec.templates_service),
        spec.get_all_templates,
        lambda: [spec.template(label) for label in ("one", "two")],
    )

    await _start(services)
    assert [call.kwargs["name"] for call in create_item.call_args_list] == persisted

    monkeypatch.setattr(
        getattr(services, spec.items_service),
        spec.get_all_items,
        lambda: [spec.item(f"new {label}", label) for label in ("one", "two")],
    )
    await _stop(services)
    saved = await _get_saved(services)
    assert _names(saved[spec.key]) == {label: [f"new {label}"] for label in persisted}


@pytest.mark.parametrize(
    ("config", "started"),
    [
        ({"autostart": False}, []),
        ({"labels": {"one": {"autostart": False}}}, ["two"]),
        ({"autostart": False, "labels": {"one": {"autostart": True}}}, ["one"]),
    ],
    ids=["kind-excluded", "label-excluded", "label-included"],
)
async def test_the_config_chooses_which_listeners_start_again(
    make_server, config_file, monkeypatch, config, started
):
    config_file.write_text(json.dumps({"listeners": config}))
    _, services = await make_server()
    await _put_saved(
        services,
        {
            "listeners": {
                label: [
                    _LISTENERS.entry(label) | {"previously_running": True},
                    _LISTENERS.entry(f"stopped {label}"),
                ]
                for label in ("one", "two")
            }
        },
    )
    await _load(services)
    created = []
    _patch_items(monkeypatch, services, _LISTENERS, created)
    monkeypatch.setattr(
        services.listener_templates,
        "get_all",
        lambda: [_LISTENERS.template(label) for label in ("one", "two")],
    )
    start_listener = AsyncMock()
    monkeypatch.setattr(services.listeners, "start", start_listener)

    await _start(services)

    assert len(created) == 4
    started_ids = [call.kwargs["listener_id"] for call in start_listener.mock_calls]
    assert [
        listener.name
        for listener in created
        if str(listener.listener_id) in started_ids
    ] == started


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        '{"listener": {}}',
        # Agent generators are never started.
        '{"agent_generators": {"autostart": true}}',
    ],
    ids=["invalid", "unknown-key", "autostart-of-agent-generators"],
)
async def test_an_invalid_config_stops_the_plugin_from_loading(
    make_server, config_file, content
):
    config_file.write_text(content)
    _, services = await make_server()
    with pytest.raises(PluginSetupError, match=re.escape(str(config_file))):
        await _load(services)
    assert not services.events.get_handlers(event_type=EventType.SERVER_STOPPING)


# --- Entries ---


@both_kinds
async def test_one_that_fails_is_logged_and_the_rest_are_restored(
    make_server, monkeypatch, spec
):
    _, services = await make_server()
    await _put_saved(
        services,
        {
            spec.key: {
                "gone": [spec.entry("orphan")],
                "label": [spec.entry("fails to be created"), spec.entry("fine")],
            }
        },
    )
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
    (warning,) = await reported(plugin, EventLogEntryType.WARNING)
    assert "'gone'" in warning
    (error,) = await reported(plugin, EventLogEntryType.ERROR)
    assert "cannot create" in error


@both_kinds
async def test_a_failing_template_lookup_keeps_what_was_saved_and_restores_the_other(
    make_server, monkeypatch, spec
):
    other = _other(spec)
    _, services = await make_server()
    await _put_saved(
        services,
        {
            spec.key: {"label": [spec.entry("kept")]},
            other.key: {"label": [other.entry("restored")]},
        },
    )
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
    (error,) = await reported(plugin, EventLogEntryType.ERROR)
    assert "templates unavailable" in error
    saved = await _get_saved(services)
    # What could not be restored is not replaced by what exists now.
    assert _names(saved[spec.key]) == {"label": ["kept"]}
    # The other kind is saved from what exists now.
    assert _names(saved[other.key]) == {"label": ["restored", "made later"]}


# --- Listeners ---


async def test_a_restore_cut_short_keeps_what_was_saved(make_server, monkeypatch):
    entries = [_LISTENERS.entry("first"), _LISTENERS.entry("second")]
    entries[0]["previously_running"] = True
    original = {"listeners": {"label": entries}}
    _, services = await make_server()
    await _put_saved(services, original)
    await _load(services)
    created = []
    _patch_items(monkeypatch, services, _LISTENERS, created)

    async def cancelled_start(listener_id):
        # As when the server is stopped while it is still starting.
        raise asyncio.CancelledError

    monkeypatch.setattr(services.listeners, "start", cancelled_start)

    with pytest.raises(asyncio.CancelledError):
        await _run_start_handler(services)
    await _stop(services)

    # Only the first listener was restored; saving it alone would lose the second.
    assert len(created) == 1
    assert await _get_saved(services) == original


async def test_running_listeners_are_started_again_after_a_restart(
    make_server, monkeypatch
):
    # First run: one running and one stopped listener when the server shuts down.
    server, services = await make_server()
    running = _LISTENERS.item("running", "http", State.RUNNING)
    stopped = _LISTENERS.item("stopped", "http", State.STOPPED)

    async def stop_listener(listener_id):
        # The server stops listeners after the stop event; the plugin must have saved
        # them as running before this happens.
        running.status.state = State.STOPPED

    async def while_serving():
        monkeypatch.setattr(
            services.listeners,
            "get_all",
            lambda: [running, stopped],
        )
        monkeypatch.setattr(services.listeners, "stop", stop_listener)

    await _run_server(monkeypatch, server, services, while_serving)

    # Second run: both are created again from the template, and only the one that
    # was running is started.
    _, services = await make_server()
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
        services.listener_templates,
        "get_all",
        lambda: [template],
    )
    monkeypatch.setattr(
        services.listeners,
        "create",
        create_listener,
    )
    monkeypatch.setattr(services.listeners, "start", start_listener)
    await _start(services)

    assert list(created) == ["running", "stopped"]
    start_listener.assert_awaited_once_with(
        listener_id=str(created["running"].listener_id)
    )
    assert await reported(plugin, EventLogEntryType.ERROR) == []


async def test_a_listener_that_fails_to_start_stays_created(make_server, monkeypatch):
    entries = [_LISTENERS.entry("fails to start"), _LISTENERS.entry("starts")]
    for entry in entries:
        entry["previously_running"] = True
    _, services = await make_server()
    await _put_saved(services, {"listeners": {"label": entries}})
    plugin = await _load(services)
    created = []
    _patch_items(monkeypatch, services, _LISTENERS, created)
    started = []

    async def start_listener(listener_id):
        if listener_id == str(created[0].listener_id):
            raise OSError("port in use")
        started.append(listener_id)

    monkeypatch.setattr(services.listeners, "start", start_listener)

    await _start(services)

    assert [listener.name for listener in created] == ["fails to start", "starts"]
    assert started == [str(created[1].listener_id)]
    (error,) = await reported(plugin, EventLogEntryType.ERROR)
    assert "port in use" in error


# --- Agent generators ---


async def test_agent_generators_are_created_again_after_a_restart(
    make_server, monkeypatch
):
    server, services = await make_server()
    agent_generator = _AGENT_GENERATORS.item(
        "windows-http", "http_agent", parameters={"callback_host": "10.0.0.1"}
    )

    async def while_serving():
        monkeypatch.setattr(
            services.agent_generators,
            "get_all",
            lambda: [agent_generator],
        )

    await _run_server(monkeypatch, server, services, while_serving)

    _, services = await make_server()
    plugin = await _load(services)
    template = _AGENT_GENERATORS.template("http_agent")
    create_agent_generator = MagicMock(
        side_effect=lambda **kwargs: SimpleNamespace(name=kwargs["name"])
    )
    monkeypatch.setattr(
        services.agent_templates,
        "get_all",
        lambda: [template],
    )
    monkeypatch.setattr(
        services.agent_generators,
        "create",
        create_agent_generator,
    )
    await _start(services)

    create_agent_generator.assert_called_once_with(
        agent_template_id=str(template.agent_template_id),
        parameters={"callback_host": "10.0.0.1"},
        name="windows-http",
        description="windows-http description",
    )
    assert await reported(plugin, EventLogEntryType.ERROR) == []
