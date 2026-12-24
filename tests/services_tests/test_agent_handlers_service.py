import pathlib
from types import SimpleNamespace

import pytest

from consortium.server.exceptions.service_exceptions.agent_handlers_service_exceptions import (
    AgentHandlerNotFoundError,
    DuplicateAgentTypeNameError,
)
from consortium.server.services.agent_handlers_service import AgentHandlersService
from consortium.server.services.extensions.extension_registry import (
    ExtensionRegistry,
)
from consortium.server.services.extensions.extensions_service import ExtensionsService
from consortium.server.services.extensions.kinds.agent_handler_kind import (
    AgentHandlerKind,
)
from consortium.server.services.release_service import ReleaseService
from tests.extension_services_helpers import make_extension_services
from tests.services_tests.conftest import make_app_service
from tests.services_tests.mocks.fake_extensions import write_fake_extension
from tests.services_tests.mocks.paths_service import make_mock_paths_service

pytestmark = pytest.mark.anyio

_CONSORTIUM_ROOT = pathlib.Path(__file__).parents[2]


@pytest.fixture
def env(extension_directory):
    """The agent handlers service over an extensions service that loads handlers."""
    kind = AgentHandlerKind()
    registry = ExtensionRegistry()
    return SimpleNamespace(
        handlers=AgentHandlersService(
            extension_registry=registry,
            agent_handler_kind=kind,
        ),
        extensions=ExtensionsService(
            kinds=[kind],
            registry=registry,
            release_service=ReleaseService(
                release_json_file=_CONSORTIUM_ROOT / "data" / "release.json"
            ),
            paths_service=make_mock_paths_service(
                consortium_root=extension_directory.parent
            ),
            app_service=make_app_service(),
            get_extension_services=lambda extension_label: make_extension_services(),
            extensions_directory=extension_directory,
        ),
        root=extension_directory,
    )


def _write_handler(env, name: str, agent_type: str) -> pathlib.Path:
    return write_fake_extension(
        root=env.root,
        directory_name=name,
        kind="agent-handler",
        label=f"fake.{name}",
        agent_type=agent_type,
    )


async def test_a_handler_is_found_by_the_agent_type_it_owns_while_it_is_loaded(env):
    first = await env.extensions.load_extension_from_directory(
        _write_handler(env, "first", agent_type="type_1")
    )
    second = await env.extensions.load_extension_from_directory(
        _write_handler(env, "second", agent_type="type_2")
    )

    assert env.handlers.get_all_agent_handlers() == [first, second]
    assert env.handlers.get_agent_handler_by_agent_type("type_1") is first
    assert env.handlers.get_agent_handler_by_agent_type("type_2") is second

    await env.extensions.unload_extension(label=first.label)

    assert env.handlers.get_all_agent_handlers() == [second]
    with pytest.raises(AgentHandlerNotFoundError, match="'type_1'"):
        env.handlers.get_agent_handler_by_agent_type("type_1")


async def test_a_handler_cannot_own_the_agent_type_of_a_loaded_handler(env):
    first = await env.extensions.load_extension_from_directory(
        _write_handler(env, "first", agent_type="shared")
    )
    second = _write_handler(env, "second", agent_type="shared")

    with pytest.raises(DuplicateAgentTypeNameError):
        await env.extensions.load_extension_from_directory(second)
    assert env.handlers.get_all_agent_handlers() == [first]

    # The agent type is free again once its owner is gone, so a reload keeps it too.
    reloaded = await env.extensions.reload_extension(label=first.label)
    assert env.handlers.get_agent_handler_by_agent_type("shared") is reloaded
    await env.extensions.unload_extension(label=first.label)
    replacement = await env.extensions.load_extension_from_directory(second)
    assert env.handlers.get_agent_handler_by_agent_type("shared") is replacement
