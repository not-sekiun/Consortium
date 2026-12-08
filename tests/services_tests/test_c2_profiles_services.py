import pathlib
import shutil
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.server.exceptions.service_exceptions.agent_profiles_service_exceptions import (
    AgentProfileNotFoundError,
)
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    ListenerTypeNotFoundError,
)
from consortium.server.exceptions.service_exceptions.listener_profiles_service_exceptions import (
    ListenerProfileNotFoundError,
)
from consortium.server.services.agent_profiles_service import AgentProfilesService
from consortium.server.services.c2_types_service import C2TypesService
from consortium.server.services.component_loader_services.agent_profile_loader_service import (
    AgentProfileLoaderService,
)
from consortium.server.services.component_loader_services.listener_profile_loader_service import (
    ListenerProfileLoaderService,
)
from consortium.server.services.component_registry_services.agent_profile_registry_service import (
    AgentProfileRegistryService,
)
from consortium.server.services.component_registry_services.listener_profile_registry_service import (
    ListenerProfileRegistryService,
)
from consortium.server.services.listener_profiles_service import ListenerProfilesService
from consortium.server.services.release_service import ReleaseService
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]
_API_MOCKS = _CONSORTIUM_ROOT / "tests" / "api_tests" / "mocks"
_AGENT_TYPE = "mock_alpha"
_LISTENER_TYPE = "mock_consortium_1"

# The agent and listener profile services wired as the server wires them: real loaders
# and registries sharing one C2TypesService. The profiles are copies of the API suite's
# mocks written into a temporary root, so each test imports fresh classes (a listener
# type's registered compatible agent types live on its class), and the agent's template
# is edited to declare the listener's type compatible.


@pytest.fixture
def c2(component_directory):
    agent_directory = component_directory / "agent"
    listener_directory = component_directory / "listener"
    shutil.copytree(_API_MOCKS / "mock_agent_1", agent_directory)
    shutil.copytree(_API_MOCKS / "mock_listener_1", listener_directory)
    template = agent_directory / "agent_template.py"
    source = template.read_text(encoding="utf-8")
    assert "compatible_listener_types = set()" in source
    template.write_text(
        source.replace(
            "compatible_listener_types = set()",
            f"compatible_listener_types = {{{_LISTENER_TYPE!r}}}",
        ),
        encoding="utf-8",
    )

    paths_service = make_mock_paths_service(
        consortium_root=component_directory.parent,
        agents_directory=component_directory,
        listeners_directory=component_directory,
    )
    loader_arguments = {
        "release_service": ReleaseService(
            release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
        ),
        "paths_service": paths_service,
        "get_component_services": MagicMock(),
    }
    agent_registry = AgentProfileRegistryService(
        component_loader_service=AgentProfileLoaderService(**loader_arguments),
        component_framework_directory=component_directory,
    )
    listener_registry = ListenerProfileRegistryService(
        component_loader_service=ListenerProfileLoaderService(**loader_arguments),
        component_framework_directory=component_directory,
    )
    c2_types = C2TypesService(
        listener_profile_registry_service=listener_registry,
        agent_profile_registry_service=agent_registry,
    )
    return SimpleNamespace(
        types=c2_types,
        agents=AgentProfilesService(
            paths_service=paths_service,
            agent_profile_registry_service=agent_registry,
            c2_types_service=c2_types,
        ),
        listeners=ListenerProfilesService(
            paths_service=paths_service,
            listener_profile_registry_service=listener_registry,
            c2_types_service=c2_types,
        ),
        agent_directory=agent_directory,
        listener_directory=listener_directory,
    )


async def _load_agent(c2):
    return await c2.agents.load_agent_profile_from_directory(
        directory=c2.agent_directory
    )


async def _load_listener(c2):
    return await c2.listeners.load_listener_profile_from_directory(
        directory=c2.listener_directory
    )


def _compatible_agent_types(c2) -> list[str]:
    return c2.types.get_registered_compatible_agent_types_from_listener_type_name(
        listener_type_name=_LISTENER_TYPE
    )


@pytest.mark.parametrize("listener_first", [True, False], ids=["listener", "agent"])
async def test_compatibility_is_indexed_whichever_profile_loads_first(
    c2, listener_first
):
    loads = [_load_listener, _load_agent]
    for load in loads if listener_first else reversed(loads):
        await load(c2)

    assert _compatible_agent_types(c2) == [_AGENT_TYPE]
    assert c2.types.get_compatible_listener_types_from_agent_type_name(
        agent_type_name=_AGENT_TYPE
    ) == [_LISTENER_TYPE]
    assert c2.types.are_c2_types_compatible(
        agent_type_name=_AGENT_TYPE, listener_type_name=_LISTENER_TYPE
    )


@pytest.mark.parametrize("kind", ["agent", "listener"])
async def test_a_reloaded_profile_is_reindexed(c2, kind):
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)

    if kind == "agent":
        reloaded = await c2.agents.reload_agent_profile_by_agent_profile_id(
            agent_profile_id=agent.agent_profile_id
        )
        assert c2.agents.get_all_agent_profiles() == [reloaded]
    else:
        reloaded = await c2.listeners.reload_listener_profile_by_listener_profile_id(
            listener_profile_id=listener.listener_profile_id
        )
        assert c2.listeners.get_all_listener_profiles() == [reloaded]

    assert _compatible_agent_types(c2) == [_AGENT_TYPE]


async def test_unloaded_profiles_and_their_types_are_gone(c2):
    agent = await _load_agent(c2)
    listener = await _load_listener(c2)
    assert (
        c2.agents.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent.agent_profile_id
        )
        is agent
    )

    await c2.agents.unload_agent_profile_by_agent_profile_id(
        agent_profile_id=agent.agent_profile_id
    )
    await c2.listeners.unload_listener_profile_by_listener_profile_id(
        listener_profile_id=listener.listener_profile_id
    )

    assert c2.agents.get_all_agent_profiles() == []
    assert c2.listeners.get_all_listener_profiles() == []
    assert c2.types.get_all_agent_types() == []
    with pytest.raises(AgentProfileNotFoundError):
        c2.agents.get_agent_profile_by_agent_profile_id(
            agent_profile_id=agent.agent_profile_id
        )
    with pytest.raises(ListenerProfileNotFoundError):
        c2.listeners.get_listener_profile_by_listener_profile_id(
            listener_profile_id=listener.listener_profile_id
        )
    with pytest.raises(ListenerTypeNotFoundError):
        c2.types.get_listener_type_by_name(listener_type_name=_LISTENER_TYPE)
