import pathlib
from types import SimpleNamespace

import pytest

from consortium.server.exceptions.service_exceptions.extensions_service_exceptions import (
    ExtensionDependencyNotFoundError,
    ExtensionHasDependentsError,
)
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.agent_profiles_service import AgentProfilesService
from consortium.server.services.agent_templates_service import AgentTemplatesService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.extensions.kinds.agent_profile_kind import (
    AgentProfileKind,
)
from consortium.server.services.extensions.kinds.event_hook_kind import EventHookKind
from consortium.server.services.extensions.kinds.listener_profile_kind import (
    ListenerProfileKind,
)
from consortium.server.services.extensions.kinds.plugin_kind import PluginKind
from consortium.server.services.listener_profiles_service import ListenerProfilesService
from consortium.server.services.listener_templates_service import (
    ListenerTemplatesService,
)
from consortium.server.services.release_service import ReleaseService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import RecordingEventsService, make_app_service
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]
_EXTENSIONS_ROOT = _CONSORTIUM_ROOT / "consortium" / "extensions"
_EULA_HANDLER_DIR = _EXTENSIONS_ROOT / "handlers" / "consortium" / "eula"
_EULA_PYTHON_DIR = _EXTENSIONS_ROOT / "agents" / "consortium" / "eula" / "python"
_EULA_GOLANG_DIR = _EXTENSIONS_ROOT / "agents" / "consortium" / "eula" / "golang"
_HTTP_LISTENER_DIR = _EXTENSIONS_ROOT / "listeners" / "consortium" / "http"

_EULA_CAPABILITY_NAMES = {
    "cat",
    "cd",
    "cp",
    "delay",
    "disconnect",
    "download",
    "kill",
    "ls",
    "mv",
    "ping",
    "pwd",
    "rm",
    "shell",
    "sleep",
    "upload",
}


@pytest.fixture
def env():
    registry = ExtensionRegistry()
    handler_kind = AgentHandlerKind()
    agent_kind = AgentProfileKind(
        extension_registry=registry,
        agent_handler_kind=handler_kind,
    )
    listener_kind = ListenerProfileKind()
    event_hook_kind = EventHookKind(events_service=RecordingEventsService())
    plugin_kind = PluginKind()
    agent_handlers_service = AgentHandlersService(
        extension_registry=registry,
        agent_handler_kind=handler_kind,
    )
    agent_profiles_service = AgentProfilesService(
        extension_registry=registry,
        agent_profile_kind=agent_kind,
    )
    agent_templates_service = AgentTemplatesService(
        agent_profiles_service=agent_profiles_service,
    )
    listener_profiles_service = ListenerProfilesService(
        extension_registry=registry,
        listener_profile_kind=listener_kind,
    )
    listener_templates_service = ListenerTemplatesService(
        listener_profiles_service=listener_profiles_service,
    )
    extension_services = make_extension_services(
        agent_handlers_service=agent_handlers_service,
        agent_templates_service=agent_templates_service,
        listener_templates_service=listener_templates_service,
    )
    extensions_service = ExtensionsService(
        kinds=[listener_kind, handler_kind, agent_kind, event_hook_kind, plugin_kind],
        registry=registry,
        release_service=ReleaseService(
            release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
        ),
        paths_service=make_mock_paths_service(
            consortium_root=_CONSORTIUM_ROOT,
            extensions_directory=_EXTENSIONS_ROOT,
        ),
        app_service=make_app_service(),
        get_extension_services=lambda extension_label: extension_services,
        extensions_directory=_EXTENSIONS_ROOT,
    )
    return SimpleNamespace(
        extensions=extensions_service,
        handlers=agent_handlers_service,
        agent_templates=agent_templates_service,
        listener_templates=listener_templates_service,
    )


async def test_bundled_eula_handler_and_profiles_load_together(env):
    await env.extensions.load_extension_from_directory(_HTTP_LISTENER_DIR)
    await env.extensions.load_extension_from_directory(_EULA_HANDLER_DIR)
    await env.extensions.load_extension_from_directory(_EULA_PYTHON_DIR)
    await env.extensions.load_extension_from_directory(_EULA_GOLANG_DIR)

    handler = env.handlers.get_agent_handler_by_agent_type("eula_multi")
    assert handler.label == "consortium.handlers.eula"
    assert set(handler.capabilities) == _EULA_CAPABILITY_NAMES

    templates = {
        template.label: template
        for template in env.agent_templates.get_all_agent_templates()
    }
    assert set(templates) == {
        "consortium.agents.eula_python",
        "consortium.agents.eula_golang",
    }
    for template in templates.values():
        assert template.agent_type == "eula_multi"
        assert template.compatible_listener_types == {"http_consortium"}
        generator = template.create_agent_generator()
        assert generator.agent_type == "eula_multi"
        assert generator.compatible_listener_types == {"http_consortium"}

    compatible = env.agent_templates.get_agent_templates_by_compatible_listener_type(
        listener_type="http_consortium"
    )
    assert {template.label for template in compatible} == set(templates)


async def test_framework_discovery_loads_bundled_eula_extensions_without_errors(env):
    discovered = env.extensions.discover_extensions(
        disabled_types=("plugin", "event-hook"),
    )
    assert discovered.errored == []

    await env.extensions.load_framework_extensions(
        disabled_types=("plugin", "event-hook"),
    )
    handler = env.handlers.get_agent_handler_by_agent_type("eula_multi")
    assert handler.label == "consortium.handlers.eula"
    assert {
        template.label for template in env.agent_templates.get_all_agent_templates()
    } >= {"consortium.agents.eula_python", "consortium.agents.eula_golang"}


@pytest.mark.parametrize("profile_dir", [_EULA_PYTHON_DIR, _EULA_GOLANG_DIR])
async def test_eula_profiles_require_their_handler(env, profile_dir):
    with pytest.raises(ExtensionDependencyNotFoundError):
        await env.extensions.load_extension_from_directory(profile_dir)

    await env.extensions.load_extension_from_directory(_EULA_HANDLER_DIR)
    profile = await env.extensions.load_extension_from_directory(profile_dir)

    with pytest.raises(ExtensionHasDependentsError):
        await env.extensions.unload_extension(label="consortium.handlers.eula")

    await env.extensions.unload_extension(label=profile.label)
    await env.extensions.unload_extension(label="consortium.handlers.eula")
