import asyncio
import pathlib
from types import SimpleNamespace
from unittest.mock import MagicMock

import packaging.requirements as requirements
import pytest
from fastapi import APIRouter, FastAPI
from loguru import logger

from consortium.api.models.enums import State
from consortium.framework.event_hooks import EventType
from consortium.framework.framework_exceptions.plugins_framework_exceptions import (
    PluginStartError,
)
from consortium.framework.plugins import BasePlugin
from consortium.framework.service_exceptions.event_hooks_service_exceptions import (
    EventHookTeardownError,
)
from consortium.framework.service_exceptions.extensions_service_exceptions import (
    ConflictingExtensionLabelError,
    DuplicateExtensionLabelError,
    ExtensionDependencyCycleError,
    ExtensionDependencyNotFoundError,
    ExtensionDependsOnInvalidExtensionDependencyError,
    ExtensionDiscoveryFileSystemError,
    ExtensionHasDependentsError,
    ExtensionLabelNotFoundError,
    ExtensionRequiresServerRestartError,
    ExtensionsServiceShuttingDownError,
    ExtensionStillStartingError,
    ExtensionSymbolNotFoundError,
    ExtensionUnloadInProgressError,
    InternalExtensionError,
    InvalidExtensionManifestFileJSONError,
    InvalidExtensionManifestFileSchemaError,
)
from consortium.framework.service_exceptions.plugins_service_exceptions import (
    PluginSetupError,
    PluginStopTimeoutError,
    PluginTeardownError,
)
from consortium.server.models.server_models import ExtensionTimeoutsConfigModel
from consortium.server.services.events_service import EventsService
from consortium.server.services.extension_app_service import ExtensionAppService
from consortium.server.services.extensions import extensions_service
from consortium.server.services.extensions.extension_load_order import (
    resolve_extension_load_order,
)
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_template_kind import (
    AgentTemplateKind,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.listener_template_kind import (
    ListenerTemplateKind,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.plugins_service import PluginsService
from consortium.server.services.release_service import ReleaseService
from consortium.server.utils import background_task_utils
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import (
    make_app_service,
    with_extension_timeouts,
)
from tests.services_tests.mocks import extension_recorder as recorder
from tests.services_tests.mocks.fake_extensions import write_fake_extension
from tests.services_tests.mocks.paths_service import make_mock_paths_service
from tests.services_tests.mocks.plugins.mock_plugin_valid.plugin import Plugin

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]

LISTENER = "fake.listener"
HANDLER = "fake.handler"
AGENT = "fake.agent"
PLUGIN = "fake.plugin"
HOOK = "fake.hook"


@pytest.fixture(autouse=True)
def reset_recorder():
    recorder.reset()
    yield
    recorder.reset()


@pytest.fixture
def log_messages():
    messages: list[str] = []
    handler_id = logger.add(lambda message: messages.append(str(message)), level="INFO")
    yield messages
    logger.remove(handler_id)


@pytest.fixture
def env(extension_directory, extension_timeouts):
    """An ExtensionsService over the five real kinds, loading from a temporary root."""
    app_service = make_app_service()
    events_service = EventsService()
    registry = ExtensionRegistry()
    agent_handler_kind = AgentHandlerKind()
    kinds = SimpleNamespace(
        plugin=PluginKind(extension_timeouts=extension_timeouts),
        event_hook=EventHookKind(
            events_service=events_service, extension_timeouts=extension_timeouts
        ),
        listener=ListenerTemplateKind(),
        agent_handler=agent_handler_kind,
        agent=AgentTemplateKind(
            extension_registry=registry, agent_handler_kind=agent_handler_kind
        ),
    )
    service = ExtensionsService(
        # In priority order: independent extensions load in it and shut down in the
        # reverse of it.
        kinds=[
            kinds.listener,
            kinds.agent_handler,
            kinds.agent,
            kinds.event_hook,
            kinds.plugin,
        ],
        registry=registry,
        release_service=ReleaseService(
            release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
        ),
        paths_service=make_mock_paths_service(
            consortium_root=extension_directory.parent
        ),
        app_service=app_service,
        get_extension_services=lambda extension_label: make_extension_services(
            events_service=events_service,
            extension_app_service=ExtensionAppService(
                extension_label=extension_label,
                app_service=app_service,
                users_service=MagicMock(),
                authorization_service=MagicMock(),
            ),
        ),
        extensions_directory=extension_directory,
        extension_timeouts=extension_timeouts,
    )
    return SimpleNamespace(
        service=service,
        registry=registry,
        root=extension_directory,
        kinds=kinds,
        events=events_service,
        app=app_service,
    )


def write(env, directory_name, kind, label, **options) -> pathlib.Path:
    return write_fake_extension(env.root, directory_name, kind, label, **options)


def write_chain(env) -> dict[str, pathlib.Path]:
    """One extension of each kind, each depending on the one before it.

    The directories are named so that discovery meets them in the reverse of the order
    they have to load in.
    """
    return {
        HOOK: write(env, "a_hook", "event-hook", HOOK, dependencies={PLUGIN}),
        PLUGIN: write(
            env, "b_plugin", "plugin", PLUGIN, dependencies={AGENT}, autostart=True
        ),
        AGENT: write(
            env, "c_agent", "agent", AGENT, dependencies={HANDLER}, agent_type="type"
        ),
        HANDLER: write(
            env,
            "d_handler",
            "agent-handler",
            HANDLER,
            dependencies={LISTENER},
            agent_type="type",
        ),
        LISTENER: write(env, "e_listener", "listener", LISTENER),
    }


async def running(plugin: BasePlugin) -> None:
    # `start()` returns once the plugin has started; its run loop reaches RUNNING after.
    async with asyncio.timeout(2):
        while plugin.status.state != State.RUNNING:
            await asyncio.sleep(0.001)


class Gate:
    """Holds a hook of a fake extension until the test lets it go."""

    def __init__(self, hook: str, label: str) -> None:
        self._entered = asyncio.Event()
        self._open = asyncio.Event()
        recorder.callbacks[(hook, label)] = self._wait

    async def _wait(self) -> None:
        self._entered.set()
        await self._open.wait()

    async def entered(self) -> None:
        async with asyncio.timeout(2):
            await self._entered.wait()

    def open(self) -> None:
        self._open.set()


def registry_is_idle(env) -> bool:
    registry = env.service._registry
    return not registry._reserved and not registry._unloading


def labels(env, kind=None) -> list[str]:
    return [extension.label for extension in env.service.get_extensions(kind)]


async def test_dependent_extensions_of_every_kind_load_in_dependency_order(env):
    write_chain(env)

    await env.service.load_framework_extensions()

    assert labels(env) == [LISTENER, HANDLER, AGENT, PLUGIN, HOOK]
    plugin = env.service.get_extension_by_label(PLUGIN)
    assert isinstance(plugin, BasePlugin)
    await running(plugin)
    assert labels(env, env.kinds.listener) == [LISTENER]
    assert labels(env, env.kinds.agent_handler) == [HANDLER]
    assert labels(env, env.kinds.agent) == [AGENT]
    assert labels(env, env.kinds.plugin) == [PLUGIN]
    assert labels(env, env.kinds.event_hook) == [HOOK]
    assert [d.label for d in env.service.get_dependents(PLUGIN)] == [HOOK]
    await env.service.shutdown_framework_extensions()


async def test_the_extensions_of_a_bundle_load_and_can_share_code(env):
    # A bundle is a folder of extensions, which `consortium extension install` places
    # whole, so its extensions can import from each other.
    write(env, "bundles/acme/a_hook", "event-hook", HOOK, dependencies={PLUGIN})
    write(env, "bundles/acme/b_plugin", "plugin", PLUGIN)
    bundle = env.root / "bundles" / "acme"
    (bundle / "bundle.json").write_text('{"name": "acme"}', encoding="utf-8")
    (bundle / "b_plugin" / "shared.py").write_text("NAME = 'x'\n", encoding="utf-8")
    hook_module = bundle / "a_hook" / "event_hook.py"
    hook_module.write_text(
        "from ..b_plugin.shared import NAME\n"
        + hook_module.read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    await env.service.load_framework_extensions()

    assert labels(env) == [PLUGIN, HOOK]
    await env.service.shutdown_framework_extensions()


@pytest.mark.parametrize("folder", ["a_hook", "z_hook"])
async def test_extensions_that_share_a_class_get_the_same_one_whatever_their_folders(
    env, folder
):
    # Extensions are imported in the order of their folders, so the hook is imported
    # before the plugin it imports from ("b_plugin") or after it.
    plugin_directory = write(env, "b_plugin", "plugin", PLUGIN)
    hook_directory = write(env, folder, "event-hook", HOOK, dependencies={PLUGIN})
    (plugin_directory / "shared.py").write_text(
        "class Shared:\n    pass\n", encoding="utf-8"
    )
    for module, shared in (
        (plugin_directory / "plugin.py", ".shared"),
        (hook_directory / "event_hook.py", "..b_plugin.shared"),
    ):
        with module.open("a", encoding="utf-8") as file:
            file.write(f"\n    from {shared} import Shared as shared_class\n")

    await env.service.load_framework_extensions()

    plugin = env.service.get_extension_by_label(PLUGIN)
    hook = env.service.get_extension_by_label(HOOK)
    assert hook.shared_class is plugin.shared_class


async def test_an_extension_that_failed_to_load_is_loaded_from_its_changed_files(env):
    directory = write(env, "plugin", "plugin", PLUGIN)
    helper = directory / "helper.py"
    helper.write_text("VALUE = 'broken'\n", encoding="utf-8")
    with (directory / "plugin.py").open("a", encoding="utf-8") as file:
        file.write("\n    from .helper import VALUE as helper_value\n")
    recorder.failures[("setup", PLUGIN)] = RuntimeError("broken")
    await env.service.load_framework_extensions()
    assert labels(env) == []

    recorder.failures.clear()
    helper.write_text("VALUE = 'the fixed version'\n", encoding="utf-8")
    plugin = await env.service.load_extension_from_directory(directory)

    assert plugin.helper_value == "the fixed version"


async def test_the_same_extensions_load_one_by_one_in_dependency_order(env):
    directories = write_chain(env)
    service = env.service

    # Loading one before what it depends on is refused, and changes nothing.
    with pytest.raises(ExtensionDependencyNotFoundError):
        await service.load_extension_from_directory(directories[HOOK])
    assert labels(env) == []

    listener = await service.load_extension_from_directory(directories[LISTENER])
    handler = await service.load_extension_from_directory(directories[HANDLER])
    agent = await service.load_extension_from_directory(
        directories[AGENT], kind=env.kinds.agent
    )
    plugin = await service.load_extension_from_directory(directories[PLUGIN])
    hook = await service.load_extension_from_directory(directories[HOOK])

    assert labels(env) == [LISTENER, HANDLER, AGENT, PLUGIN, HOOK]
    for label, extension in zip(
        [LISTENER, HANDLER, AGENT, PLUGIN, HOOK],
        [listener, handler, agent, plugin, hook],
        strict=True,
    ):
        assert service.get_extension_by_label(label) is extension
    assert service.get_extensions(env.kinds.agent) == [agent]
    # The plugin has `autostart` set, so loading it on its own starts it.
    await running(plugin)
    await service.shutdown_framework_extensions()


@pytest.mark.parametrize(
    ("dependent_kind", "dependency_kind"),
    [("listener", "plugin"), ("agent", "agent-handler"), ("plugin", "event-hook")],
)
async def test_an_extension_loads_after_the_extension_of_another_kind_it_depends_on(
    env, dependent_kind, dependency_kind
):
    # The dependent's directory sorts first, so directory order is the wrong order.
    write(
        env,
        "a_dependent",
        dependent_kind,
        "fake.dependent",
        dependencies={"fake.base"},
        agent_type="type",
    )
    write(env, "b_base", dependency_kind, "fake.base", agent_type="type")

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.base", "fake.dependent"]


@pytest.mark.parametrize("ignore_enabled", [False, True])
async def test_extensions_of_a_disabled_type_are_not_even_imported(env, ignore_enabled):
    directory = write(env, "plugin", "plugin", PLUGIN)
    imported = directory / "imported"
    with (directory / "plugin.py").open("a", encoding="utf-8") as module:
        module.write(f"\nopen({str(imported)!r}, 'w').close()\n")
    write(env, "needs_plugin", "event-hook", HOOK, dependencies={PLUGIN})
    write(env, "listener", "listener", LISTENER)

    await env.service.load_framework_extensions(
        ignore_enabled=ignore_enabled, disabled_types=["plugin"]
    )

    # The hook is left out too, since what it depends on is missing.
    assert labels(env) == [LISTENER]
    assert not imported.exists()

    # Only loading at startup is affected: it can still be loaded by itself.
    await env.service.load_extension_from_directory(directory)
    assert imported.exists()
    assert PLUGIN in labels(env)


async def test_extensions_in_a_cycle_and_their_dependents_are_skipped_and_the_rest_load(
    env,
):
    write(env, "cycle_a", "plugin", "fake.cycle_a", dependencies={"fake.cycle_b"})
    write(env, "cycle_b", "event-hook", "fake.cycle_b", dependencies={"fake.cycle_a"})
    write(env, "waits", "agent", "fake.waits", dependencies={"fake.cycle_a"})
    write(env, "free", "listener", "fake.free")
    write(env, "after_free", "plugin", "fake.after_free", dependencies={"fake.free"})

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.free", "fake.after_free"]
    assert registry_is_idle(env)

    # Each skipped extension is reported with the generic error, whatever its kind.
    discovered = env.service.discover_extensions()
    _, skipped = resolve_extension_load_order(
        extensions=discovered.found,
        already_loaded_extensions=[],
    )
    errors = {extension.label: error for extension, error in skipped}
    assert type(errors["fake.cycle_a"]) is ExtensionDependencyCycleError
    assert type(errors["fake.cycle_b"]) is ExtensionDependencyCycleError
    assert (
        type(errors["fake.waits"]) is ExtensionDependsOnInvalidExtensionDependencyError
    )


async def test_a_label_cannot_be_used_by_two_extensions_whatever_their_kinds(env):
    first = write(env, "first", "plugin", "fake.same")
    second = write(env, "second", "event-hook", "fake.same")
    await env.service.load_extension_from_directory(first)

    with pytest.raises(Exception) as refused:
        await env.service.load_extension_from_directory(second)

    assert type(refused.value) is DuplicateExtensionLabelError
    assert labels(env) == ["fake.same"]
    assert recorder.labels_of("setup") == ["fake.same"]
    assert registry_is_idle(env)


async def test_extensions_of_different_kinds_sharing_a_label_are_all_skipped(env):
    write(env, "plugin", "plugin", "fake.same")
    write(env, "hook", "event-hook", "fake.same")
    write(env, "other", "listener", "fake.other")

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.other"]


async def test_a_manifest_without_a_type_is_always_refused(env):
    directory = write(env, "untyped", "plugin", "fake.untyped", declare_type=False)

    for kind in (None, env.kinds.plugin):
        with pytest.raises(InvalidExtensionManifestFileSchemaError) as refused:
            await env.service.load_extension_from_directory(directory, kind=kind)
        assert type(refused.value) is InvalidExtensionManifestFileSchemaError
    assert labels(env) == []


async def test_discovery_reports_a_manifest_without_a_type_as_errored(env):
    write(env, "untyped", "plugin", "fake.untyped", declare_type=False)

    discovered = env.service.discover_extensions()

    assert discovered.found == []
    assert [(path.name, type(error)) for path, error in discovered.errored] == [
        ("untyped", InvalidExtensionManifestFileSchemaError)
    ]


async def test_a_kind_that_does_not_match_the_type_of_the_manifest_is_refused(env):
    directory = write(env, "plugin", "plugin", "fake.plugin")

    with pytest.raises(InvalidExtensionManifestFileSchemaError):
        await env.service.load_extension_from_directory(
            directory, kind=env.kinds.event_hook
        )

    assert labels(env) == []
    assert registry_is_idle(env)


async def test_discovery_sorts_extensions_into_found_disabled_and_errored(env):
    write(env, "plugin", "plugin", "fake.plugin")
    write(env, "hook", "event-hook", "fake.hook", enabled=False)
    broken = write(env, "broken", "listener", "fake.broken")
    (broken / "manifest.json").write_text("{", encoding="utf-8")
    symbol = write(env, "symbol", "plugin", "fake.symbol")
    (symbol / "manifest.json").write_text(
        '{"entry_point": "plugin:Nope", "enabled": true, "type": "plugin"}',
        encoding="utf-8",
    )

    result = env.service.discover_extensions()

    assert [(found.kind.manifest_type, found.label) for found in result.found] == [
        ("plugin", "fake.plugin")
    ]
    assert [path.name for path in result.disabled] == ["hook"]
    errors = {path.name: type(error) for path, error in result.errored}
    assert errors == {
        "broken": InvalidExtensionManifestFileJSONError,
        "symbol": ExtensionSymbolNotFoundError,
    }
    # Discovery registers nothing.
    assert labels(env) == []

    forced = env.service.discover_extensions(ignore_enabled=True)
    assert sorted(found.label for found in forced.found) == [
        "fake.hook",
        "fake.plugin",
    ]


async def test_a_failure_of_the_initial_scan_is_raised(env, monkeypatch):
    def fail(directory):
        raise PermissionError("denied")

    monkeypatch.setattr(extensions_service, "find_extension_manifests", fail)

    with pytest.raises(ExtensionDiscoveryFileSystemError):
        env.service.discover_extensions()
    with pytest.raises(ExtensionDiscoveryFileSystemError):
        await env.service.load_framework_extensions()


async def test_an_unexpected_error_from_one_extension_is_contained_to_it(
    env, monkeypatch
):
    write(env, "good", "listener", "fake.good")
    bad = write(env, "bad", "plugin", "fake.bad")
    loader = env.service._get_loader(env.kinds.plugin)
    real = loader.discover_extension

    def flaky(directory, ignore_enabled_extension_flag=False):
        if directory == bad:
            raise TypeError("unexpected loader failure")
        return real(
            directory=directory,
            ignore_enabled_extension_flag=ignore_enabled_extension_flag,
        )

    monkeypatch.setattr(loader, "discover_extension", flaky)

    result = env.service.discover_extensions()

    assert [found.label for found in result.found] == ["fake.good"]
    ((path, error),) = result.errored
    assert (path, type(error)) == (bad, InternalExtensionError)


@pytest.mark.parametrize("path", ["discovery", "batch load"])
async def test_an_extension_inside_another_extension_is_not_loaded_and_is_warned_about(
    env, path
):
    outer = write(env, "outer", "plugin", "fake.outer")
    inner = write_fake_extension(outer / "bundled", "inner", "plugin", "fake.inner")
    # An unrelated file that only shares the manifest's name is not warned about.
    (outer / "payload").mkdir()
    (outer / "payload" / "manifest.json").write_text('{"manifest_version": 3}')
    warnings: list[str] = []
    sink_id = logger.add(lambda message: warnings.append(str(message)), level="WARNING")
    try:
        if path == "discovery":
            found = env.service.discover_extensions().found
        else:
            await env.service.load_framework_extensions()
            found = env.service.get_extensions()
    finally:
        logger.remove(sink_id)

    assert len(found) == 1
    hidden = [warning for warning in warnings if "inside the extension" in warning]
    assert len(hidden) == 1
    # Quoted, so the outer path is not matched as a prefix of the inner one.
    assert f"'{inner}'" in hidden[0]
    assert f"'{outer}'" in hidden[0]


async def test_loading_a_disabled_extension_returns_nothing(env):
    directory = write(env, "off", "plugin", "fake.off", enabled=False)

    assert await env.service.load_extension_from_directory(directory) is None
    assert labels(env) == []
    assert (
        await env.service.load_extension_from_directory(directory, ignore_enabled=True)
        is not None
    )


# --- Loading an extension that is already instantiated ---


async def test_loading_an_instance_binds_the_server_services(env):
    plugin = Plugin()
    assert plugin._services is None

    await env.service.load_extension(loaded=plugin, kind=env.kinds.plugin)

    assert plugin.services.events_service is env.events
    # Bound on the instance only, as the loader binds it.
    assert Plugin._services is None


# The listeners and agent generators a template creates take their services from it.
@pytest.mark.parametrize("kind,label", [("listener", LISTENER), ("agent", AGENT)])
async def test_loading_a_template_instance_binds_its_services(env, kind, label):
    # An agent only loads if it depends on the handler of its agent type.
    handler = write(env, "handler", "agent-handler", HANDLER, agent_type="type")
    await env.service.load_extension_from_directory(handler)
    path = write(env, kind, kind, label, dependencies={HANDLER}, agent_type="type")
    template = await env.service.load_extension_from_directory(path)
    await env.service.unload_extension(label)
    template._services = None

    await env.service.load_extension(loaded=template, kind=getattr(env.kinds, kind))

    assert template.services.events_service is env.events


async def test_loading_an_instance_keeps_services_already_bound(env):
    plugin = Plugin()
    bound = SimpleNamespace()
    plugin._services = bound

    await env.service.load_extension(loaded=plugin, kind=env.kinds.plugin)

    assert plugin.services is bound


# --- Concurrency: reserving, committing and releasing a label ---


async def test_of_two_concurrent_loads_of_a_label_exactly_one_wins(env):
    first = write(env, "first", "plugin", "fake.same")
    second = write(env, "second", "event-hook", "fake.same")

    results = await asyncio.gather(
        env.service.load_extension_from_directory(first),
        env.service.load_extension_from_directory(second),
        return_exceptions=True,
    )

    assert sum(isinstance(result, Exception) for result in results) == 1
    assert labels(env) == ["fake.same"]
    assert registry_is_idle(env)


async def test_a_label_is_held_while_its_extension_sets_up(env):
    first = write(env, "first", "plugin", "fake.same")
    second = write(env, "second", "event-hook", "fake.same")
    gate = Gate("setup", "fake.same")

    loading = asyncio.create_task(env.service.load_extension_from_directory(first))
    await gate.entered()
    # Not registered yet, so not a duplicate, but the label is taken.
    assert labels(env) == []
    with pytest.raises(ConflictingExtensionLabelError):
        await env.service.load_extension_from_directory(second)
    gate.open()
    await loading

    assert labels(env) == ["fake.same"]
    assert registry_is_idle(env)


async def test_a_load_that_fails_gives_its_label_back(env):
    first = write(env, "first", "plugin", "fake.same")
    second = write(env, "second", "event-hook", "fake.same")
    recorder.failures[("setup", "fake.same")] = RuntimeError("boom")

    with pytest.raises(PluginSetupError):
        await env.service.load_extension_from_directory(first)
    assert labels(env) == []
    assert registry_is_idle(env)

    del recorder.failures[("setup", "fake.same")]
    await env.service.load_extension_from_directory(second)
    assert labels(env) == ["fake.same"]


async def test_a_load_that_is_cancelled_gives_its_label_back(env):
    first = write(env, "first", "plugin", "fake.same")
    gate = Gate("setup", "fake.same")

    loading = asyncio.create_task(env.service.load_extension_from_directory(first))
    await gate.entered()
    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading

    assert labels(env) == []
    assert registry_is_idle(env)
    del recorder.callbacks[("setup", "fake.same")]
    await env.service.load_extension_from_directory(first)
    assert labels(env) == ["fake.same"]


async def test_the_registry_lock_is_never_held_while_extension_code_runs(env):
    held = []

    async def check():
        held.append(env.service._registry._lock.locked())

    plugin = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    hook = write(env, "hook", "event-hook", "fake.hook")
    for hook_name in ("setup", "start", "stop", "teardown"):
        recorder.callbacks[(hook_name, "fake.plugin")] = check
    for hook_name in ("setup", "teardown"):
        recorder.callbacks[(hook_name, "fake.hook")] = check

    await running(await env.service.load_extension_from_directory(plugin))
    await env.service.load_extension_from_directory(hook)
    await env.service.unload_extension("fake.hook")
    await env.service.unload_extension("fake.plugin")

    # Setup, start, stop and teardown of the plugin, setup and teardown of the hook.
    assert held == [False] * 6


async def test_an_extension_can_load_another_while_it_sets_up(env):
    outer = write(env, "outer", "plugin", "fake.outer")
    inner = write(env, "inner", "event-hook", "fake.inner")

    async def load_inner():
        await env.service.load_extension_from_directory(inner)

    recorder.callbacks[("setup", "fake.outer")] = load_inner

    async with asyncio.timeout(5):
        await env.service.load_extension_from_directory(outer)

    assert labels(env) == ["fake.inner", "fake.outer"]
    assert registry_is_idle(env)


# --- Unloading and reloading ---


async def test_an_extension_with_dependents_cannot_be_unloaded_or_reloaded(env):
    base = write(env, "base", "plugin", "fake.base", autostart=True)
    dependent = write(
        env, "dependent", "event-hook", "fake.dependent", dependencies={"fake.base"}
    )
    plugin = await env.service.load_extension_from_directory(base)
    await running(plugin)
    hook = await env.service.load_extension_from_directory(dependent)

    for refused in (env.service.unload_extension, env.service.reload_extension):
        with pytest.raises(ExtensionHasDependentsError):
            await refused("fake.base")

    # Nothing changed: still loaded, still running, never torn down.
    assert env.service.get_extensions() == [plugin, hook]
    assert plugin.status.state == State.RUNNING
    assert recorder.labels_of("teardown") == []
    assert registry_is_idle(env)

    # Once the dependent is unloaded, the base can be too.
    assert await env.service.unload_extension("fake.dependent") is hook
    assert await env.service.unload_extension("fake.base") is plugin
    assert labels(env) == []
    assert recorder.calls[-3:] == [
        ("teardown", "fake.dependent"),
        ("stop", "fake.base"),
        ("teardown", "fake.base"),
    ]


async def test_an_extension_that_is_still_loading_counts_as_a_dependent(env):
    base = write(env, "base", "plugin", "fake.base")
    dependent = write(
        env, "dependent", "event-hook", "fake.dependent", dependencies={"fake.base"}
    )
    await env.service.load_extension_from_directory(base)
    gate = Gate("setup", "fake.dependent")

    loading = asyncio.create_task(env.service.load_extension_from_directory(dependent))
    await gate.entered()
    # It is not loaded yet, so it is not listed, but unloading what it depends on would
    # leave it loaded without its dependency.
    assert env.service.get_dependents("fake.base") == []
    with pytest.raises(ExtensionHasDependentsError):
        await env.service.unload_extension("fake.base")
    with pytest.raises(ExtensionHasDependentsError):
        await env.service.reload_extension("fake.base")
    gate.open()
    await loading

    assert labels(env) == ["fake.base", "fake.dependent"]
    assert [d.label for d in env.service.get_dependents("fake.base")] == [
        "fake.dependent"
    ]


async def test_an_event_hook_is_unsubscribed_when_it_is_unloaded(env):
    directory = write(env, "hook", "event-hook", "fake.hook")
    hook = await env.service.load_extension_from_directory(directory)
    assert hook.subscribed_event_types

    await env.service.unload_extension("fake.hook")

    assert not hook.subscribed_event_types
    assert recorder.labels_of("teardown") == ["fake.hook"]


async def test_an_extension_is_loaded_again_by_a_reload(env):
    plugin_directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    old = await env.service.load_extension_from_directory(plugin_directory)
    await running(old)
    hook_directory = write(env, "hook", "event-hook", "fake.hook")
    await env.service.load_extension_from_directory(hook_directory)

    new = await env.service.reload_extension("fake.plugin")

    assert new is not old
    assert env.service.get_extension_by_label("fake.plugin") is new
    assert labels(env) == ["fake.hook", "fake.plugin"]
    await running(new)
    assert recorder.labels_of("teardown") == ["fake.plugin"]

    # A manifest that now says disabled leaves the extension unloaded.
    (plugin_directory / "manifest.json").write_text(
        '{"entry_point": "plugin:Plugin", "enabled": false, "type": "plugin"}',
        encoding="utf-8",
    )
    assert await env.service.reload_extension("fake.plugin") is None
    assert labels(env) == ["fake.hook"]
    await env.service.shutdown_framework_extensions()


async def test_a_reload_gives_the_unload_and_the_load_their_own_timeouts(env):
    directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    await running(await env.service.load_extension_from_directory(directory))
    gate = Gate("start", "fake.plugin")

    # The new plugin takes longer to start than the unload may take: only the load's
    # timeout applies to its start.
    reloading = asyncio.create_task(
        env.service.reload_extension("fake.plugin", unload_timeout=0.01, load_timeout=2)
    )
    await gate.entered()
    await asyncio.sleep(0.05)
    gate.open()
    new = await reloading

    await running(new)
    assert recorder.labels_of("start") == ["fake.plugin", "fake.plugin"]
    await env.service.shutdown_framework_extensions()


async def test_an_extension_that_is_not_loaded_cannot_be_unloaded_or_found(env):
    with pytest.raises(ExtensionLabelNotFoundError):
        await env.service.unload_extension("fake.nothing")
    with pytest.raises(ExtensionLabelNotFoundError):
        await env.service.reload_extension("fake.nothing")
    with pytest.raises(ExtensionLabelNotFoundError):
        env.service.get_extension_by_label("fake.nothing")
    with pytest.raises(ExtensionLabelNotFoundError):
        env.service.get_dependents("fake.nothing")


async def test_an_unload_that_fails_leaves_the_extension_loaded_as_it_was(env):
    base = write(env, "base", "plugin", "fake.base")
    dependent = write(
        env, "dependent", "event-hook", "fake.dependent", dependencies={"fake.base"}
    )
    plugin = await env.service.load_extension_from_directory(base)
    recorder.failures[("teardown", "fake.base")] = RuntimeError("boom")

    with pytest.raises(PluginTeardownError):
        await env.service.unload_extension("fake.base")

    assert env.service.get_extension_by_label("fake.base") is plugin
    assert registry_is_idle(env)
    # It is still a dependency, and can be depended on again.
    await env.service.load_extension_from_directory(dependent)
    await env.service.unload_extension("fake.dependent")

    # `force` unloads it whatever its teardown does.
    assert await env.service.unload_extension("fake.base", force=True) is plugin
    assert labels(env) == []


async def test_an_extension_being_unloaded_cannot_be_unloaded_again_used_or_replaced(
    env,
):
    base = write(env, "base", "plugin", "fake.base")
    dependent = write(
        env, "dependent", "event-hook", "fake.dependent", dependencies={"fake.base"}
    )
    replacement = write(env, "replacement", "event-hook", "fake.base")
    await env.service.load_extension_from_directory(base)
    gate = Gate("teardown", "fake.base")

    unloading = asyncio.create_task(env.service.unload_extension("fake.base"))
    await gate.entered()
    with pytest.raises(ExtensionUnloadInProgressError):
        await env.service.unload_extension("fake.base")
    # Nothing new can depend on it, and its label is not free yet.
    with pytest.raises(ExtensionDependencyNotFoundError):
        await env.service.load_extension_from_directory(dependent)
    with pytest.raises(ConflictingExtensionLabelError):
        await env.service.load_extension_from_directory(replacement)
    gate.open()
    await unloading

    assert labels(env) == []
    assert registry_is_idle(env)
    await env.service.load_extension_from_directory(replacement)
    assert labels(env) == ["fake.base"]


async def test_an_unload_that_is_cancelled_leaves_the_extension_loaded(env):
    base = write(env, "base", "plugin", "fake.base")
    plugin = await env.service.load_extension_from_directory(base)
    gate = Gate("teardown", "fake.base")

    unloading = asyncio.create_task(env.service.unload_extension("fake.base"))
    await gate.entered()
    unloading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await unloading

    assert env.service.get_extension_by_label("fake.base") is plugin
    assert registry_is_idle(env)
    del recorder.callbacks[("teardown", "fake.base")]
    await env.service.unload_extension("fake.base")


# --- Starting ---


async def test_a_plugin_loaded_on_its_own_is_started_only_if_it_autostarts(env):
    on = write(env, "on", "plugin", "fake.on", autostart=True)
    off = write(env, "off", "plugin", "fake.off")

    started = await env.service.load_extension_from_directory(on)
    stopped = await env.service.load_extension_from_directory(off)

    await running(started)
    assert stopped.status.state == State.INITIALIZED
    await env.service.shutdown_framework_extensions()


async def test_a_plugin_that_fails_to_start_stays_loaded_and_the_error_is_raised(env):
    directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    recorder.failures[("start", "fake.plugin")] = RuntimeError("boom")

    with pytest.raises(Exception, match="boom"):
        await env.service.load_extension_from_directory(directory)

    plugin = env.service.get_extension_by_label("fake.plugin")
    assert plugin.status.state in (State.INITIALIZED, State.FATAL)
    assert recorder.labels_of("teardown") == []
    assert registry_is_idle(env)
    # Being loaded, it can be unloaded.
    del recorder.failures[("start", "fake.plugin")]
    await env.service.unload_extension("fake.plugin", force=True)


@with_extension_timeouts(start=0.05)
async def test_a_plugin_that_does_not_start_in_time_at_startup_is_logged_with_the_reason(
    env, log_messages
):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    recorder.callbacks[("start", "fake.plugin")] = asyncio.Event().wait

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.plugin"]
    assert any("0.05 seconds" in message for message in log_messages)


async def test_a_plugin_that_fails_to_start_at_startup_stays_loaded_with_its_dependents(
    env,
):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    write(env, "hook", "event-hook", "fake.hook", dependencies={"fake.plugin"})
    write(env, "other", "plugin", "fake.other", autostart=True)
    recorder.failures[("start", "fake.plugin")] = RuntimeError("boom")

    await env.service.load_framework_extensions()

    assert sorted(labels(env)) == ["fake.hook", "fake.other", "fake.plugin"]
    assert labels(env).index("fake.plugin") < labels(env).index("fake.hook")
    assert env.service.get_extension_by_label("fake.plugin").status.state in (
        State.INITIALIZED,
        State.FATAL,
    )
    await running(env.service.get_extension_by_label("fake.other"))
    await env.service.shutdown_framework_extensions()


async def test_an_extension_whose_dependency_failed_to_set_up_is_not_loaded(env):
    write(env, "plugin", "plugin", "fake.plugin")
    write(env, "hook", "event-hook", "fake.hook", dependencies={"fake.plugin"})
    write(env, "other", "listener", "fake.other")
    recorder.failures[("setup", "fake.plugin")] = RuntimeError("boom")

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.other"]
    assert recorder.labels_of("setup") == ["fake.plugin"]
    assert registry_is_idle(env)


# --- HTTP routes ---


def _label_serving(env, path):
    return env.app.get_registration_for_path(path=path).extension_label


def _register_routes(env, label):
    env.app.attach_app(app=FastAPI())
    env.app.include_router(APIRouter(), extension_label=label, prefix="/fake")


@pytest.mark.parametrize("kind", ["plugin", "event-hook"])
async def test_the_http_routes_of_an_extension_that_fails_to_set_up_are_dropped(
    env, kind
):
    write(env, "extension", kind, "fake.extension")

    async def register_routes_and_fail():
        _register_routes(env, label="fake.extension")
        raise RuntimeError("boom")

    recorder.callbacks[("setup", "fake.extension")] = register_routes_and_fail

    await env.service.load_framework_extensions()

    assert labels(env) == []
    assert env.app.get_registration_for_path(path="/fake/page") is None
    assert registry_is_idle(env)


async def test_a_plugin_that_fails_to_start_keeps_its_http_routes(env):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    recorder.failures[("start", "fake.plugin")] = RuntimeError("boom")
    _register_routes(env, label="fake.plugin")

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.plugin"]
    assert _label_serving(env, path="/fake/page") == "fake.plugin"


# Writes a listener whose template registers a mount in its `__init__`, then fails if
# `fails` is set. A template has no setup hook, so that is where it registers.
def _write_http_listener(env, directory_name, label, fails=False, **options):
    directory = write(env, directory_name, "listener", label, **options)
    with (directory / "listener_template.py").open("a", encoding="utf-8") as file:
        file.write(
            "\n    def __init__(self):\n"
            "        super().__init__()\n"
            "        self.services.extension_app_service.mount(\n"
            '            path="/fake", app=lambda scope, receive, send: None\n'
            "        )\n"
        )
        if fails:
            file.write('        raise RuntimeError("boom")\n')


async def test_a_template_can_register_http_routes_in_its_init(env):
    _write_http_listener(env, "listener", "fake.listener")
    env.app.attach_app(app=FastAPI())

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.listener"]
    assert _label_serving(env, path="/fake/page") == "fake.listener"


async def test_the_url_of_a_template_that_failed_to_load_is_free(env):
    _write_http_listener(env, "first", "fake.a_failing", fails=True)
    _write_http_listener(env, "second", "fake.b_working")
    env.app.attach_app(app=FastAPI())

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.b_working"]
    assert _label_serving(env, path="/fake/page") == "fake.b_working"
    assert registry_is_idle(env)


async def test_an_extension_that_cannot_register_its_http_routes_is_skipped(env):
    # The second one asks for a URL that the first one has.
    _write_http_listener(env, "first", "fake.a_first")
    _write_http_listener(env, "second", "fake.b_second")
    env.app.attach_app(app=FastAPI())

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.a_first"]
    assert _label_serving(env, path="/fake/page") == "fake.a_first"


async def test_a_skipped_extension_is_never_created(env):
    _write_http_listener(env, "lonely", "fake.lonely", dependencies={"fake.missing"})
    _write_http_listener(env, "first", "fake.same")
    _write_http_listener(env, "second", "fake.same")
    env.app.attach_app(app=FastAPI())

    await env.service.load_framework_extensions()

    assert labels(env) == []
    assert env.app.get_registration_for_path(path="/fake/page") is None


async def test_an_extension_refused_its_label_is_never_created(env):
    write(env, "plugin", "plugin", "fake.same")
    await env.service.load_framework_extensions()
    _write_http_listener(env, "listener", "fake.same")
    env.app.attach_app(app=FastAPI())

    with pytest.raises(DuplicateExtensionLabelError):
        await env.service.load_extension_from_directory(env.root / "listener")

    assert env.app.get_registration_for_path(path="/fake/page") is None


@pytest.mark.parametrize("force", [False, True])
@pytest.mark.parametrize(
    "kind", ["plugin", "event-hook", "listener", "agent", "agent-handler"]
)
async def test_an_extension_of_any_kind_with_http_routes_cannot_be_unloaded(
    env, kind, force
):
    # An agent only loads if it depends on the handler of its agent type.
    write(env, "handler", "agent-handler", HANDLER, agent_type="type")
    write(
        env,
        "extension",
        kind,
        "fake.extension",
        dependencies={HANDLER},
        agent_type="type" if kind == "agent" else None,
    )
    await env.service.load_framework_extensions()
    _register_routes(env, label="fake.extension")

    with pytest.raises(ExtensionRequiresServerRestartError):
        await env.service.unload_extension(label="fake.extension", force=force)

    assert "fake.extension" in labels(env)
    assert recorder.labels_of("teardown") == []
    assert registry_is_idle(env)


async def test_failures_do_not_abort_startup(env):
    write(env, "hook", "event-hook", "fake.hook")
    write(env, "plugin", "plugin", "fake.plugin")
    write(env, "other", "listener", "fake.other")
    recorder.failures[("setup", "fake.hook")] = RuntimeError("boom")
    recorder.failures[("setup", "fake.plugin")] = RuntimeError("boom")

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.other"]


# --- Shutdown ---


async def _load_running_chain(env):
    write(env, "p1", "plugin", "fake.p1", autostart=True)
    write(env, "p2", "plugin", "fake.p2", dependencies={"fake.p1"}, autostart=True)
    write(env, "hook", "event-hook", "fake.hook", dependencies={"fake.p2"})
    write(env, "listener", "listener", "fake.listener")
    await env.service.load_framework_extensions()
    for label in ("fake.p1", "fake.p2"):
        await running(env.service.get_extension_by_label(label))
    recorder.calls.clear()


# Every runnable stops first, last loaded first. Then every extension is torn down, each
# after `before_teardown`, never before one that depends on it: the hook depends on p2, so
# it goes before the plugins although plugins otherwise go first. The listener comes last
# and has nothing recorded but its `before_teardown`.
_SHUTDOWN_CALLS = [
    ("stop", "fake.p2"),
    ("stop", "fake.p1"),
    ("before_teardown", ""),
    ("teardown", "fake.hook"),
    ("before_teardown", ""),
    ("teardown", "fake.p2"),
    ("before_teardown", ""),
    ("teardown", "fake.p1"),
    ("before_teardown", ""),
]


async def test_shutdown_stops_everything_before_tearing_down_in_reverse_order(env):
    await _load_running_chain(env)
    hook = env.service.get_extension_by_label("fake.hook")
    subscribed_during_teardown = []

    async def record_subscriptions():
        subscribed_during_teardown.append(hook.subscribed_event_types)

    async def before_teardown():
        recorder.calls.append(("before_teardown", ""))

    recorder.callbacks[("teardown", "fake.hook")] = record_subscriptions

    await env.service.shutdown_framework_extensions(before_teardown=before_teardown)

    assert recorder.calls == _SHUTDOWN_CALLS
    # The hook was unsubscribed before its own teardown ran.
    assert subscribed_during_teardown == [frozenset()]
    assert labels(env) == []
    assert registry_is_idle(env)


async def test_errors_during_shutdown_do_not_stop_it(env):
    await _load_running_chain(env)
    hook = env.service.get_extension_by_label("fake.hook")
    recorder.failures[("stop", "fake.p2")] = RuntimeError("boom")
    recorder.failures[("teardown", "fake.hook")] = RuntimeError("boom")
    recorder.failures[("teardown", "fake.p1")] = RuntimeError("boom")

    async def failing_before_teardown():
        recorder.calls.append(("before_teardown", ""))
        raise RuntimeError("boom")

    await env.service.shutdown_framework_extensions(
        before_teardown=failing_before_teardown
    )

    assert recorder.calls == _SHUTDOWN_CALLS
    assert labels(env) == []
    # The hook is unsubscribed whatever its teardown does.
    assert not hook.subscribed_event_types
    assert registry_is_idle(env)


async def test_shutdown_waits_for_a_plugin_that_is_still_starting(env):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    gate = Gate("start", "fake.plugin")

    loading = asyncio.create_task(env.service.load_framework_extensions(timeout=None))
    await gate.entered()
    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    await asyncio.sleep(0.05)
    assert not shutting_down.done()
    gate.open()
    await shutting_down
    await loading

    assert recorder.labels_of("stop") == ["fake.plugin"]
    assert labels(env) == []


@with_extension_timeouts(shutdown=0.05)
async def test_shutdown_cancels_the_start_of_a_plugin_that_hangs(env):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    gate = Gate("start", "fake.plugin")

    loading = asyncio.create_task(env.service.load_framework_extensions(timeout=None))
    await gate.entered()
    plugin = env.service.get_extension_by_label("fake.plugin")
    async with asyncio.timeout(5):
        await env.service.shutdown_framework_extensions()
        # A plugin that fails to start does not fail the batch.
        await asyncio.gather(loading, return_exceptions=True)

    assert plugin.status.state is State.INITIALIZED
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []


async def test_a_batch_starts_nothing_more_once_shutdown_has_begun(env):
    write(env, "a", "plugin", "fake.a", autostart=True)
    write(env, "b", "plugin", "fake.b", autostart=True)
    gate = Gate("start", "fake.a")

    loading = asyncio.create_task(env.service.load_framework_extensions(timeout=None))
    await gate.entered()
    # Shutdown skips `fake.b`, which has not started, and waits for `fake.a`.
    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    while not env.service._registry._closed:
        await asyncio.sleep(0)
    gate.open()
    await shutting_down
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await loading

    # `fake.b` was never started, so nothing is left running unstopped.
    assert recorder.labels_of("start") == ["fake.a"]
    assert recorder.labels_of("stop") == ["fake.a"]
    assert labels(env) == []


@with_extension_timeouts(shutdown=0.05)
async def test_shutdown_gives_up_on_a_plugin_that_never_finishes_starting(env):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    gate = Gate("start", "fake.plugin")

    loading = asyncio.create_task(env.service.load_framework_extensions(timeout=None))
    await gate.entered()
    await env.service.shutdown_framework_extensions()

    assert recorder.labels_of("stop") == []
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []
    gate.open()
    await loading


async def _load_draining_plugin(env):
    """A running plugin that goes on working for a moment after it is stopped."""
    directory = write(env, "plugin", "plugin", PLUGIN, autostart=True)
    with (directory / "plugin.py").open("a", encoding="utf-8") as file:
        file.write(
            "\n    async def on_running(self):\n"
            "        await self.stop_event.wait()\n"
            '        await recorder.run("drain", self.label)\n'
            '        recorder.calls.append(("drained", self.label))\n'
        )
    plugin = await env.service.load_extension_from_directory(directory)
    await running(plugin)
    recorder.calls.clear()
    return plugin


def _take_down(env, path, **options):
    if path == "shutdown":
        return env.service.shutdown_framework_extensions()
    return env.service.unload_extension(PLUGIN, **options)


@pytest.mark.parametrize("path", ["shutdown", "unload"])
@pytest.mark.parametrize("already_stopped", [False, True])
async def test_a_plugin_is_not_torn_down_until_its_run_has_finished(
    env, path, already_stopped
):
    plugin = await _load_draining_plugin(env)
    gate = Gate("drain", PLUGIN)
    if already_stopped:
        await plugin.stop()
        await gate.entered()

    taking_down = asyncio.create_task(_take_down(env, path))
    await gate.entered()
    await asyncio.sleep(0.05)
    assert "teardown" not in [call for call, _ in recorder.calls]
    gate.open()
    await taking_down

    assert recorder.calls[-2:] == [("drained", PLUGIN), ("teardown", PLUGIN)]


@pytest.mark.parametrize(
    ("path", "options"), [("shutdown", {}), ("unload", {"force": True})]
)
@with_extension_timeouts(stop=0.05, shutdown=0.05)
async def test_a_stopped_plugin_that_works_past_the_timeout_is_cancelled(
    env, path, options
):
    plugin = await _load_draining_plugin(env)
    Gate("drain", PLUGIN)

    await _take_down(env, path, **options)

    # Its run is over: this returns at once.
    async with asyncio.timeout(1):
        await plugin.wait_until_stopped()
    assert recorder.calls[-1] == ("teardown", PLUGIN)
    assert "drained" not in [call for call, _ in recorder.calls]
    assert labels(env) == []


async def test_an_unload_is_refused_while_a_stopped_plugin_works_past_the_timeout(env):
    await _load_draining_plugin(env)
    gate = Gate("drain", PLUGIN)

    with pytest.raises(PluginStopTimeoutError):
        await env.service.unload_extension(PLUGIN, timeout=0.05)
    assert labels(env) == [PLUGIN]
    assert "teardown" not in [call for call, _ in recorder.calls]

    # Once it is done, it unloads.
    gate.open()
    await env.service.unload_extension(PLUGIN)
    assert recorder.calls[-2:] == [("drained", PLUGIN), ("teardown", PLUGIN)]


@pytest.mark.parametrize("restart", [False, True], ids=["start", "restart"])
async def test_a_plugin_cannot_be_started_once_shutdown_has_begun(env, restart):
    plugins = PluginsService(
        extension_registry=env.registry,
        plugin_kind=env.kinds.plugin,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )
    plugin = await _load_draining_plugin(env)
    gate = Gate("drain", PLUGIN)
    if restart:
        # In the background: it starts the plugin again once it has stopped.
        await plugins.restart_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    else:
        await plugin.stop()
    await gate.entered()

    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    await asyncio.sleep(0.05)
    if not restart:
        with pytest.raises(ExtensionsServiceShuttingDownError):
            await plugins.start_plugin_by_plugin_id(plugin_id=plugin.plugin_id)
    gate.open()
    await shutting_down
    await asyncio.sleep(0.05)

    assert plugin.status.state is State.STOPPED
    assert recorder.labels_of("start") == []


async def test_shutdown_with_nothing_loaded_does_nothing(env):
    await env.service.shutdown_framework_extensions()
    assert labels(env) == []


# --- Reads ---


async def test_reads_cover_every_kind_in_load_order(env):
    write_chain(env)
    await env.service.load_framework_extensions()

    assert labels(env) == [LISTENER, HANDLER, AGENT, PLUGIN, HOOK]
    assert [e.label for e in env.service.get_dependents(LISTENER)] == [HANDLER]
    assert env.service.get_dependents(HOOK) == []
    with pytest.raises(ValueError, match="not one of this service's"):
        env.service.get_extensions(
            PluginKind(extension_timeouts=ExtensionTimeoutsConfigModel())
        )
    await env.service.shutdown_framework_extensions()


# --- Kind priority: the order independent extensions load and shut down in ---


async def test_independent_extensions_load_in_the_order_of_the_kinds_not_of_labels(env):
    # By label the plugin would come first. The kinds are in priority order, so the
    # event hook is set up (subscribed) first and does not miss what the plugin emits.
    write(env, "plugin", "plugin", "fake.a_plugin")
    write(env, "hook", "event-hook", "fake.z_hook")
    write(env, "handler", "agent-handler", "fake.n_handler", agent_type="type")
    write(
        env,
        "agent",
        "agent",
        "fake.m_agent",
        dependencies={"fake.n_handler"},
        agent_type="type",
    )
    write(env, "listener", "listener", "fake.y_listener")

    await env.service.load_framework_extensions()

    assert labels(env) == [
        "fake.y_listener",
        "fake.n_handler",
        "fake.m_agent",
        "fake.z_hook",
        "fake.a_plugin",
    ]
    assert recorder.labels_of("setup") == ["fake.z_hook", "fake.a_plugin"]

    # And in reverse on shutdown: the plugin is torn down before the hook.
    recorder.calls.clear()
    await env.service.shutdown_framework_extensions()
    assert recorder.labels_of("teardown") == ["fake.a_plugin", "fake.z_hook"]


async def test_the_load_order_of_extensions_of_one_kind_is_still_by_label(env):
    write(env, "b", "plugin", "fake.b")
    write(env, "a", "plugin", "fake.a")
    write(env, "c", "plugin", "fake.c", dependencies={"fake.b"})

    await env.service.load_framework_extensions()

    assert labels(env) == ["fake.a", "fake.b", "fake.c"]


def test_without_a_priority_the_load_order_breaks_ties_by_label_alone():
    def extension(label):
        return SimpleNamespace(label=label, extension_dependencies=set())

    batch = [extension("b"), extension("a")]
    unprioritised, _ = resolve_extension_load_order(
        extensions=batch, already_loaded_extensions=[]
    )
    prioritised, _ = resolve_extension_load_order(
        extensions=batch,
        already_loaded_extensions=[],
        get_priority=lambda loaded: {"a": 1, "b": 0}[loaded.label],
    )

    assert [loaded.label for loaded in unprioritised] == ["a", "b"]
    assert [loaded.label for loaded in prioritised] == ["b", "a"]


# --- Shutdown: no event reaches an event hook once its teardown has begun ---


async def test_a_queued_event_does_not_reach_a_hook_once_its_teardown_begins(env):
    write(env, "first", "event-hook", "fake.a_hook")
    write(env, "second", "event-hook", "fake.b_hook")
    await env.service.load_framework_extensions()
    emitted: list[asyncio.Task] = []

    # The other hook is torn down first. This one is then still subscribed, so its handler
    # is picked for the event and queued, and its teardown begins before the handler runs.
    async def emit_and_let_the_handler_be_queued():
        if recorder.labels_of("teardown") == ["fake.b_hook"]:
            emitted.append(
                asyncio.create_task(
                    env.events.trigger_event(EventType.AGENT_REGISTERED)
                )
            )
            await asyncio.sleep(0)

    await env.service.shutdown_framework_extensions(
        before_teardown=emit_and_let_the_handler_be_queued
    )
    assert len(emitted) == 1
    await asyncio.gather(*emitted)

    assert recorder.labels_of("teardown") == ["fake.b_hook", "fake.a_hook"]
    assert recorder.labels_of("triggered") == []


# --- Cancelling a load ---


async def test_a_cancelled_event_hook_setup_leaves_no_subscription_behind(env):
    directory = write(env, "hook", "event-hook", "fake.hook")
    gate = Gate("setup", "fake.hook")

    def subscribed():
        return env.events.get_registered_event_handlers_from_event_type(
            EventType.AGENT_REGISTERED
        )

    loading = asyncio.create_task(env.service.load_extension_from_directory(directory))
    await gate.entered()
    assert len(subscribed()) == 1
    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading

    assert subscribed() == []
    assert labels(env) == []
    # Loading it again subscribes it once.
    del recorder.callbacks[("setup", "fake.hook")]
    await env.service.load_extension_from_directory(directory)
    assert len(subscribed()) == 1


# --- Unloading what is still starting ---


async def _hold_a_plugin_while_it_starts(env):
    directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    gate = Gate("start", "fake.plugin")
    loading = asyncio.create_task(
        env.service.load_extension_from_directory(directory, timeout=None)
    )
    await gate.entered()
    plugin = env.service.get_extension_by_label("fake.plugin")
    assert plugin.status.state is State.STARTED
    return gate, loading, plugin


async def test_an_unload_waits_for_a_plugin_that_is_still_starting_and_stops_it(
    env, monkeypatch
):
    gate, loading, plugin = await _hold_a_plugin_while_it_starts(env)
    waiting_for_the_start = asyncio.Event()
    wait_until_started = plugin.wait_until_started

    async def watched():
        waiting_for_the_start.set()
        await wait_until_started()

    monkeypatch.setattr(plugin, "wait_until_started", watched)

    unloading = asyncio.create_task(
        env.service.unload_extension("fake.plugin", timeout=None)
    )
    async with asyncio.timeout(2):
        await waiting_for_the_start.wait()
    gate.open()
    await loading
    async with asyncio.timeout(2):
        assert await unloading is plugin

    # Stopped, then torn down: not torn down while starting and left running.
    assert recorder.calls[-2:] == [("stop", "fake.plugin"), ("teardown", "fake.plugin")]
    assert plugin.status.state is not State.RUNNING
    assert labels(env) == []
    assert registry_is_idle(env)


async def test_an_unload_is_refused_if_the_plugin_is_still_starting_after_the_timeout(
    env,
):
    gate, loading, plugin = await _hold_a_plugin_while_it_starts(env)

    with pytest.raises(ExtensionStillStartingError):
        await env.service.unload_extension("fake.plugin", timeout=0.01)

    # Nothing changed: still loaded, not torn down, and it can be unloaded once started.
    assert env.service.get_extension_by_label("fake.plugin") is plugin
    assert recorder.labels_of("teardown") == []
    assert registry_is_idle(env)
    gate.open()
    await loading
    await env.service.unload_extension("fake.plugin")
    assert labels(env) == []


async def test_a_forced_unload_cancels_the_start_of_a_plugin_and_tears_it_down(env):
    gate, loading, plugin = await _hold_a_plugin_while_it_starts(env)

    assert (
        await env.service.unload_extension("fake.plugin", force=True, timeout=0.01)
        is plugin
    )

    assert labels(env) == []
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert registry_is_idle(env)
    # Its start was cancelled, so it does not run once it is torn down.
    with pytest.raises(PluginStartError):
        await loading
    assert plugin.status.state is State.INITIALIZED


# --- Shutting down while extensions load or unload ---


async def test_shutdown_waits_for_a_load_under_way_and_tears_the_extension_down(
    env, monkeypatch
):
    base = write(env, "base", "plugin", "fake.base")
    dependent = write(
        env, "dependent", "plugin", "fake.dependent", dependencies={"fake.base"}
    )
    late = write(env, "late", "event-hook", "fake.late")
    await env.service.load_extension_from_directory(base)
    gate = Gate("setup", "fake.dependent")
    loading = asyncio.create_task(env.service.load_extension_from_directory(dependent))
    await gate.entered()
    registry = env.service._registry
    waiting_for_loads = asyncio.Event()
    wait_until_settled = registry.wait_until_settled

    async def watched():
        waiting_for_loads.set()
        await wait_until_settled()

    monkeypatch.setattr(registry, "wait_until_settled", watched)

    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    async with asyncio.timeout(2):
        await waiting_for_loads.wait()
    # Shutdown has begun: nothing else loads, unloads or reloads.
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.load_extension_from_directory(late)
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.unload_extension("fake.base")
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.reload_extension("fake.base")
    assert recorder.labels_of("teardown") == []
    gate.open()
    # The registry is closed, so the load is refused its commit: it tears the extension
    # down itself, and the refusal reaches its caller.
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await loading
    async with asyncio.timeout(2):
        await shutting_down

    # It was torn down before what it depends on, and nothing is left behind.
    assert recorder.labels_of("teardown") == ["fake.dependent", "fake.base"]
    assert labels(env) == []
    assert registry_is_idle(env)


@with_extension_timeouts(shutdown=0.01)
async def test_shutdown_gives_up_on_a_load_that_does_not_finish_in_time(
    env, log_messages
):
    write(env, "base", "plugin", "fake.base")
    stuck = write(
        env, "stuck", "plugin", "fake.stuck", dependencies={"fake.base"}, autostart=True
    )
    await env.service.load_extension_from_directory(
        env.root / "base", kind=env.kinds.plugin
    )
    gate = Gate("setup", "fake.stuck")
    loading = asyncio.create_task(env.service.load_extension_from_directory(stuck))
    await gate.entered()

    await env.service.shutdown_framework_extensions()

    assert recorder.labels_of("teardown") == ["fake.base"]
    assert any(
        "Still loading or unloading after 0.01 seconds: fake.stuck" in message
        for message in log_messages
    )

    # The load settles after shutdown returned: it is refused, and cleans up itself. It
    # is not started, it is torn down, and it is not left in the registry.
    gate.open()
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await loading
    assert recorder.labels_of("start") == []
    assert recorder.labels_of("teardown") == ["fake.base", "fake.stuck"]
    assert labels(env) == []
    assert registry_is_idle(env)


@with_extension_timeouts(shutdown=0.01)
async def test_cancelling_a_refused_load_does_not_interrupt_its_cleanup(env):
    stuck = write(env, "stuck", "plugin", "fake.stuck")
    setup_gate = Gate("setup", "fake.stuck")
    loading = asyncio.create_task(env.service.load_extension_from_directory(stuck))
    await setup_gate.entered()
    await env.service.shutdown_framework_extensions()

    # The commit is refused and the cleanup starts; the load is cancelled while the
    # cleanup is held in `on_teardown`.
    teardown_gate = Gate("teardown", "fake.stuck")
    setup_gate.open()
    await teardown_gate.entered()
    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading

    # The cleanup goes on without the load: the reservation is held until it finishes.
    assert not registry_is_idle(env)
    teardown_gate.open()
    async with asyncio.timeout(2):
        while not registry_is_idle(env):
            await asyncio.sleep(0)
    assert recorder.labels_of("teardown") == ["fake.stuck"]
    assert labels(env) == []


@with_extension_timeouts(shutdown=2)
async def test_a_batch_load_is_refused_when_shutdown_begins_during_it(
    env, log_messages
):
    write(env, "first", "plugin", "fake.first")
    write(env, "second", "plugin", "fake.second")
    gate = Gate("setup", "fake.first")
    loading = asyncio.create_task(env.service.load_framework_extensions())
    await gate.entered()
    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    # Let shutdown close the registry and start waiting for the load.
    while not env.service._registry._closed:
        await asyncio.sleep(0)

    gate.open()
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await loading
    await shutting_down

    # The batch stopped at the refusal: the second plugin was never set up, and the
    # refusal was not logged as an extension failing to load.
    assert recorder.labels_of("setup") == ["fake.first"]
    assert recorder.labels_of("teardown") == ["fake.first"]
    assert not any("fake.second" in message for message in log_messages)
    assert labels(env) == []
    assert registry_is_idle(env)


async def test_nothing_loads_unloads_or_reloads_once_the_server_has_shut_down(env):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    await env.service.load_extension_from_directory(directory)
    await env.service.shutdown_framework_extensions()
    other = write(env, "other", "event-hook", "fake.other")

    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.load_extension_from_directory(other)
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.unload_extension("fake.plugin")
    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.reload_extension("fake.plugin")
    assert labels(env) == []


@with_extension_timeouts(shutdown=0.01)
async def test_shutdown_leaves_an_extension_whose_unload_is_still_under_way_to_that_unload(
    env, log_messages
):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    await env.service.load_extension_from_directory(directory)
    gate = Gate("teardown", "fake.plugin")
    unloading = asyncio.create_task(env.service.unload_extension("fake.plugin"))
    await gate.entered()

    # The unload is inside `on_teardown`, and shutdown gives up waiting for it. It must
    # not tear the plugin down a second time, which here would wait for the gate too.
    async with asyncio.timeout(2):
        await env.service.shutdown_framework_extensions()

    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert any(
        "fake.plugin is still being unloaded" in message for message in log_messages
    )
    gate.open()
    await unloading
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []


# REGRESSION: an unload shutdown left alone that was then refused used to restore its
# extension on the closed registry, where nothing tore it down: it stayed loaded for
# good. It is now torn down as shutdown would have done, and the refusal still reaches
# the caller.
@with_extension_timeouts(shutdown=0.01)
async def test_an_unload_left_to_itself_by_shutdown_that_is_refused_shuts_its_extension_down(
    env, log_messages
):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    await env.service.load_extension_from_directory(directory)
    gate = Gate("teardown", "fake.plugin")
    recorder.failures[("teardown", "fake.plugin")] = RuntimeError("boom")
    unloading = asyncio.create_task(env.service.unload_extension("fake.plugin"))
    try:
        await gate.entered()
        async with asyncio.timeout(2):
            await env.service.shutdown_framework_extensions()
        assert labels(env) == ["fake.plugin"]
    finally:
        gate.open()
    with pytest.raises(PluginTeardownError):
        async with asyncio.timeout(2):
            await unloading

    # Torn down once by the refused unload, then once more as shutdown would, as a
    # refused unload is when shutdown comes after it.
    assert recorder.labels_of("teardown") == ["fake.plugin", "fake.plugin"]
    assert labels(env) == []
    assert registry_is_idle(env)
    assert any(
        "after shutdown left it to its unload" in message for message in log_messages
    )


# A cancelled one is shut down too, and a runnable it left running is stopped first:
# cancelling the unload's stop leaves the plugin running, not stuck stopping.
@with_extension_timeouts(shutdown=1)
async def test_an_unload_left_to_itself_by_shutdown_that_is_cancelled_shuts_its_extension_down(
    env,
):
    directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    plugin = await env.service.load_extension_from_directory(directory)
    await running(plugin)
    gate = Gate("stop", "fake.plugin")
    unloading = asyncio.create_task(
        env.service.unload_extension("fake.plugin", timeout=None)
    )
    try:
        await gate.entered()
        async with asyncio.timeout(2):
            await env.service.shutdown_framework_extensions()
        assert labels(env) == ["fake.plugin"]

        # The cleanup stops the plugin again, which waits on the closed gate: the
        # cancelled unload must not wait for it.
        unloading.cancel()
        with pytest.raises(asyncio.CancelledError):
            async with asyncio.timeout(0.5):
                await unloading
        assert env.service._shutdown_cleanups
    finally:
        gate.open()
    async with asyncio.timeout(2):
        while env.service._shutdown_cleanups:
            await asyncio.sleep(0.001)

    assert plugin.status.state == State.STOPPED
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []
    assert registry_is_idle(env)


# Shutdown waits for such a cleanup when the unload fails while shutdown is still
# going, so the server does not move on under it.
@with_extension_timeouts(shutdown=0.5)
async def test_shutdown_waits_for_an_unload_left_to_itself_that_fails_meanwhile(env):
    plugin_directory = write(env, "plugin", "plugin", "fake.plugin")
    hook_directory = write(env, "hook", "event-hook", "fake.hook")
    await env.service.load_extension_from_directory(plugin_directory)
    await env.service.load_extension_from_directory(hook_directory)
    unload_gate = Gate("teardown", "fake.plugin")
    recorder.failures[("teardown", "fake.plugin")] = RuntimeError("boom")
    unloading = asyncio.create_task(env.service.unload_extension("fake.plugin"))
    shutdown_gate = Gate("teardown", "fake.hook")
    cleanup_gate = asyncio.Event()
    shutting_down = None
    try:
        await unload_gate.entered()
        # Hold shutdown in the hook's teardown, then let the unload fail meanwhile.
        shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
        await shutdown_gate.entered()

        async def _second_teardown() -> None:
            await cleanup_gate.wait()

        recorder.callbacks[("teardown", "fake.plugin")] = _second_teardown
        unload_gate.open()
        async with asyncio.timeout(2):
            while not env.service._shutdown_cleanups:
                await asyncio.sleep(0.001)
        shutdown_gate.open()
        await asyncio.sleep(0.05)
        # Shutdown is waiting for the cleanup, which is held in its teardown.
        assert not shutting_down.done()
        cleanup_gate.set()
        async with asyncio.timeout(2):
            await shutting_down
            with pytest.raises(PluginTeardownError):
                await unloading
    finally:
        cleanup_gate.set()
        shutdown_gate.open()
        unload_gate.open()
    assert labels(env) == []
    assert registry_is_idle(env)


# A left unload whose stop hangs (it times out, so the unload is refused) is cleaned up
# with a bounded stop: the plugin is cancelled, not stopped forever, then torn down.
@with_extension_timeouts(shutdown=0.05)
async def test_an_unload_left_to_itself_whose_stop_hangs_has_its_plugin_cancelled(env):
    directory = write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    plugin = await env.service.load_extension_from_directory(directory)
    await running(plugin)
    gate = Gate("stop", "fake.plugin")
    unloading = asyncio.create_task(
        env.service.unload_extension("fake.plugin", timeout=0.5)
    )
    try:
        await gate.entered()
        async with asyncio.timeout(2):
            await env.service.shutdown_framework_extensions()
        # Left to the unload, which has not given up yet.
        assert labels(env) == ["fake.plugin"]
        with pytest.raises(PluginStopTimeoutError):
            async with asyncio.timeout(2):
                await unloading
    finally:
        gate.open()
    assert plugin.status.state == State.CANCELLED
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []
    assert registry_is_idle(env)


# A left event hook unload refused because its handler is still running is cleaned up
# too: the handler is cancelled, the hook torn down and unsubscribed.
@with_extension_timeouts(shutdown=0.05)
async def test_an_event_hook_unload_left_to_itself_that_is_refused_shuts_the_hook_down(
    env,
):
    directory = write(env, "hook", "event-hook", "fake.hook")
    hook = await env.service.load_extension_from_directory(directory)
    handler_gate = Gate("triggered", "fake.hook")
    trigger = asyncio.create_task(env.events.trigger_event(EventType.AGENT_REGISTERED))
    try:
        await handler_gate.entered()
        unloading = asyncio.create_task(
            env.service.unload_extension("fake.hook", timeout=0.5)
        )
        await asyncio.sleep(0.01)
        async with asyncio.timeout(2):
            await env.service.shutdown_framework_extensions()
        # Left to the unload, which has not given up yet.
        assert labels(env) == ["fake.hook"]
        with pytest.raises(EventHookTeardownError):
            async with asyncio.timeout(2):
                await unloading
    finally:
        handler_gate.open()
        async with asyncio.timeout(2):
            await asyncio.gather(trigger, return_exceptions=True)
    assert recorder.labels_of("teardown") == ["fake.hook"]
    assert not hook.subscribed_event_types
    assert labels(env) == []
    assert registry_is_idle(env)


# Shutdown's wait for cleanups also covers one that starts while it waits, after the
# ones it started waiting for have finished.
async def test_the_wait_for_shutdown_cleanups_sees_one_that_starts_late(env):
    first_done = asyncio.Event()
    release_first = asyncio.Event()
    release_late = asyncio.Event()

    async def _first() -> None:
        await release_first.wait()
        first_done.set()

    async def _late() -> None:
        await release_late.wait()

    await env.service._run_shutdown_cleanup(_first(), name="first", wait=False)
    waiting = asyncio.create_task(
        env.service._wait_for_shutdown_cleanups(cleanup_timeout=2)
    )
    try:
        await asyncio.sleep(0.01)
        await env.service._run_shutdown_cleanup(_late(), name="late", wait=False)
        release_first.set()
        async with asyncio.timeout(2):
            await first_done.wait()
        await asyncio.sleep(0.05)
        assert not waiting.done()
    finally:
        release_first.set()
        release_late.set()
    async with asyncio.timeout(2):
        await waiting
    assert not env.service._shutdown_cleanups


# Each cleanup gets its own time: a late one does not extend the wait for one that
# already had its time.
async def test_a_late_cleanup_does_not_extend_the_wait_for_a_stuck_one(env):
    stuck = asyncio.Event()

    async def _stuck() -> None:
        await stuck.wait()

    async def _quick() -> None:
        await asyncio.sleep(0.05)

    await env.service._run_shutdown_cleanup(_stuck(), name="stuck", wait=False)
    try:
        waiting = asyncio.create_task(
            env.service._wait_for_shutdown_cleanups(cleanup_timeout=0.3)
        )
        await asyncio.sleep(0.2)
        await env.service._run_shutdown_cleanup(_quick(), name="quick", wait=False)
        loop = asyncio.get_running_loop()
        started = loop.time()
        async with asyncio.timeout(2):
            await waiting
        # Gives up once the quick one is done and the stuck one's time has run out
        # (about 0.1 seconds later), not 0.3 seconds after the quick one appeared.
        assert loop.time() - started < 0.2
    finally:
        stuck.set()


# --- Shutdown refuses loads before importing anything ---


async def test_a_disabled_extension_is_refused_too_after_shutdown(env):
    directory = write(env, "off", "plugin", "fake.off", enabled=False)
    await env.service.shutdown_framework_extensions()

    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.load_extension_from_directory(directory)


async def test_a_batch_load_is_refused_as_a_whole_after_shutdown(env, log_messages):
    write(env, "plugin", "plugin", "fake.plugin")
    write(env, "hook", "event-hook", "fake.hook")
    await env.service.shutdown_framework_extensions()
    log_messages.clear()

    with pytest.raises(ExtensionsServiceShuttingDownError):
        await env.service.load_framework_extensions()

    assert recorder.labels_of("setup") == []
    assert not any("Failed to load" in message for message in log_messages)


# --- Cancelling or failing the setup of a plugin ---


class _Interrupt(BaseException):
    """A `BaseException` that is not a cancellation."""


async def test_a_cancelled_plugin_setup_is_torn_down(env):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    gate = Gate("setup", "fake.plugin")

    loading = asyncio.create_task(env.service.load_extension_from_directory(directory))
    await gate.entered()
    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading

    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []
    assert registry_is_idle(env)


@pytest.mark.parametrize("rollback_error", [asyncio.CancelledError, _Interrupt])
async def test_a_rollback_that_raises_does_not_replace_the_original_exception(
    env, rollback_error
):
    write(env, "plugin", "plugin", "fake.plugin", autostart=True)
    (discovered,) = env.service.discover_extensions().found
    kind = discovered.kind
    plugin = env.service._get_loader(kind).create_extension(discovered)
    original = _Interrupt("original")
    recorder.failures[("setup", "fake.plugin")] = original
    recorder.failures[("teardown", "fake.plugin")] = rollback_error()

    with pytest.raises(BaseException) as raised:
        await kind.on_register(plugin, {"logger": logger}, registered=[])

    assert raised.value is original
    assert recorder.labels_of("teardown") == ["fake.plugin"]


# --- Hooks that hang or let a cancellation out ---


@pytest.fixture
def short_cancel_limit(monkeypatch):
    monkeypatch.setattr(background_task_utils, "_CANCEL_TIMEOUT_SECONDS", 0.05)


# What a hook can do instead of returning, each with what the log says about it.
def _misbehave(hook, label, problem) -> str:
    if problem == "cancellation":
        # What awaiting a task that it has cancelled raises. Nothing cancelled the server.
        recorder.failures[(hook, label)] = asyncio.CancelledError()
        return "A task that it was waiting for was cancelled."
    if problem == "hang":
        Gate(hook, label)
        return "It did not finish within 0.05 seconds and was cancelled."

    async def ignore_its_cancellation():
        # Ends in the end, so that it does not outlive the test.
        async with asyncio.timeout(1):
            while True:
                try:
                    await asyncio.sleep(0.2)
                    return
                except asyncio.CancelledError:
                    continue

    recorder.callbacks[(hook, label)] = ignore_its_cancellation
    return "It was still running 0.05 seconds later."


_PROBLEMS = pytest.mark.parametrize(
    "problem", ["cancellation", "hang", "hang-and-ignore-the-cancellation"]
)


@pytest.mark.parametrize("kind", ["plugin", "event-hook"])
@_PROBLEMS
@with_extension_timeouts(setup=0.05)
async def test_a_setup_that_does_not_finish_fails_only_its_own_extension(
    env, short_cancel_limit, log_messages, kind, problem
):
    write(env, "bad", kind, "fake.a_bad")
    write(env, "good", kind, "fake.b_good")
    logged = _misbehave("setup", "fake.a_bad", problem)

    async with asyncio.timeout(2):
        await env.service.load_framework_extensions()

    assert labels(env) == ["fake.b_good"]
    assert any(logged in message for message in log_messages)
    # What it acquired until then is released, where a cancelled setup does that.
    assert recorder.labels_of("teardown") == (
        ["fake.a_bad"] if kind == "plugin" else []
    )
    assert registry_is_idle(env)


@pytest.mark.parametrize("kind", ["plugin", "event-hook"])
@_PROBLEMS
@with_extension_timeouts(teardown=0.05)
async def test_a_teardown_that_does_not_finish_does_not_stop_the_shutdown(
    env, short_cancel_limit, log_messages, kind, problem
):
    write(env, "good", kind, "fake.a_good")
    write(env, "bad", kind, "fake.b_bad")
    await env.service.load_framework_extensions()
    logged = _misbehave("teardown", "fake.b_bad", problem)

    async with asyncio.timeout(2):
        await env.service.shutdown_framework_extensions()

    assert recorder.labels_of("teardown") == ["fake.b_bad", "fake.a_good"]
    assert labels(env) == []
    assert any(logged in message for message in log_messages)


@pytest.mark.parametrize("kind", ["plugin", "event-hook"])
@pytest.mark.parametrize("force", [False, True])
@_PROBLEMS
@with_extension_timeouts(teardown=0.05)
async def test_a_teardown_that_does_not_finish_refuses_an_unload_unless_forced(
    env, short_cancel_limit, kind, force, problem
):
    await env.service.load_extension_from_directory(write(env, "bad", kind, "fake.bad"))
    message = _misbehave("teardown", "fake.bad", problem)

    async with asyncio.timeout(2):
        if force:
            await env.service.unload_extension("fake.bad", force=True)
        else:
            with pytest.raises(
                (PluginTeardownError, EventHookTeardownError), match=message
            ):
                await env.service.unload_extension("fake.bad")

    assert labels(env) == ([] if force else ["fake.bad"])
    assert registry_is_idle(env)


async def test_a_cancelled_shutdown_is_not_taken_for_a_cancellation_of_a_hook(env):
    write(env, "plugin", "plugin", "fake.plugin")
    await env.service.load_framework_extensions()
    gate = Gate("teardown", "fake.plugin")

    shutting_down = asyncio.create_task(env.service.shutdown_framework_extensions())
    await gate.entered()
    shutting_down.cancel()

    with pytest.raises(asyncio.CancelledError):
        await shutting_down


# --- Starting a plugin that is being unloaded ---


def _plugins_service(env) -> PluginsService:
    return PluginsService(
        extension_registry=env.registry,
        plugin_kind=env.kinds.plugin,
        extension_timeouts=ExtensionTimeoutsConfigModel(),
    )


async def test_a_plugin_that_is_being_unloaded_cannot_be_started(env):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    plugin = await env.service.load_extension_from_directory(directory)
    gate = Gate("teardown", "fake.plugin")
    unloading = asyncio.create_task(env.service.unload_extension("fake.plugin"))
    await gate.entered()

    with pytest.raises(PluginStartError, match="being unloaded"):
        await _plugins_service(env).start_plugin_by_plugin_id(plugin.plugin_id)
    gate.open()
    await unloading

    # Nor by whoever still holds it once it is unloaded.
    with pytest.raises(PluginStartError, match="being unloaded"):
        await plugin.start()
    assert recorder.labels_of("start") == []


# A start waits for the last run to end, so one from before the unload can still be waiting.
async def test_a_start_that_waited_since_before_the_unload_is_refused(env):
    plugin = await _load_draining_plugin(env)
    draining = Gate("drain", plugin.label)
    await plugin.stop()
    starting = asyncio.create_task(plugin.start())
    await draining.entered()
    unloading = asyncio.create_task(env.service.unload_extension(plugin.label))
    # Long enough for both to wait for the run to end.
    await asyncio.sleep(0.01)
    draining.open()

    with pytest.raises(PluginStartError, match="being unloaded"):
        await starting
    await unloading
    assert plugin.status.state is State.STOPPED
    assert recorder.labels_of("start") == []
    assert labels(env) == []


async def test_a_plugin_whose_unload_failed_can_be_started(env):
    directory = write(env, "plugin", "plugin", "fake.plugin")
    plugin = await env.service.load_extension_from_directory(directory)
    recorder.failures[("teardown", "fake.plugin")] = RuntimeError("not yet")
    with pytest.raises(PluginTeardownError):
        await env.service.unload_extension("fake.plugin")

    await _plugins_service(env).start_plugin_by_plugin_id(plugin.plugin_id)
    await running(plugin)

    recorder.failures.clear()
    await env.service.unload_extension("fake.plugin")


# --- Cancelling a start ---


async def test_a_plugin_whose_load_was_cancelled_during_its_start_can_be_unloaded(env):
    gate, loading, plugin = await _hold_a_plugin_while_it_starts(env)

    loading.cancel()
    with pytest.raises(asyncio.CancelledError):
        await loading

    # The start ended, so the plugin is not "still starting": an unload does not wait
    # out its timeout and refuse.
    assert plugin.status.state is State.INITIALIZED
    async with asyncio.timeout(2):
        assert await env.service.unload_extension("fake.plugin", timeout=0.05) is plugin
    assert recorder.labels_of("teardown") == ["fake.plugin"]
    assert labels(env) == []
    assert registry_is_idle(env)


# --- Kind priority takes one extension at a time ---


def test_an_extension_that_an_earlier_pick_made_ready_comes_before_a_later_kind():
    def extension(label, *dependencies):
        return SimpleNamespace(
            label=label,
            version=None,
            extension_dependencies={requirements.Requirement(d) for d in dependencies},
        )

    listener = extension("z_listener")
    hook = extension("y_hook", "z_listener")
    plugin = extension("a_plugin")
    priorities = {"z_listener": 0, "y_hook": 1, "a_plugin": 2}

    ordered, skipped = resolve_extension_load_order(
        extensions=[plugin, hook, listener],
        already_loaded_extensions=[],
        get_priority=lambda loaded: priorities[loaded.label],
    )
    unprioritised, _ = resolve_extension_load_order(
        extensions=[plugin, hook, listener],
        already_loaded_extensions=[],
    )

    assert skipped == []
    # The plugin is independent, but the hook is ready as soon as the listener is
    # loaded, and a hook goes before a plugin.
    assert [loaded.label for loaded in ordered] == ["z_listener", "y_hook", "a_plugin"]
    # Without a priority the ready extensions are taken a wave at a time, as before.
    assert [loaded.label for loaded in unprioritised] == [
        "a_plugin",
        "z_listener",
        "y_hook",
    ]


@with_extension_timeouts(shutdown=1)
async def test_shutdown_never_tears_an_extension_down_before_one_that_depends_on_it(
    env,
):
    # Plugins otherwise go before event hooks, so that the hooks still receive what the
    # plugins emit while they tear down. A hook that depends on a plugin goes before it.
    write(env, "provider", "plugin", "fake.provider")
    write(env, "lone_plugin", "plugin", "fake.lone_plugin")
    write(
        env, "dependent", "event-hook", "fake.dependent", dependencies={"fake.provider"}
    )
    write(env, "lone_hook", "event-hook", "fake.lone_hook")
    await env.service.load_framework_extensions()
    recorder.calls.clear()

    await env.service.shutdown_framework_extensions()

    assert [label for step, label in recorder.calls if step == "teardown"] == [
        "fake.lone_plugin",
        "fake.dependent",
        "fake.provider",
        "fake.lone_hook",
    ]
