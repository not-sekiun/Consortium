from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.agents.base_agent_type import BaseAgentType
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    AgentTypeNotFoundError,
)
from consortium.server.services.c2_types_service import C2TypesService

# The C2 type queries over a fixed set of registered profiles. How profiles get there,
# and how loading resolves agent type references, is covered on real profiles in
# test_c2_profiles_services.py.


class _AgentTypeX(BaseAgentType):
    name = "agent_x"
    agent_capabilities = set()


class _AgentTypeY(BaseAgentType):
    name = "agent_y"
    agent_capabilities = set()


@pytest.fixture
def types():
    agent_x, agent_y = _AgentTypeX(), _AgentTypeY()
    registry = MagicMock(spec=["get_extensions"])
    # The same agent type registered by two profiles.
    registry.get_extensions.return_value = [
        SimpleNamespace(agent_type=agent_x),
        SimpleNamespace(agent_type=agent_x),
        SimpleNamespace(agent_type=agent_y),
    ]
    return SimpleNamespace(
        service=C2TypesService(
            extension_registry=registry,
            agent_profile_kind=MagicMock(),
        ),
        agent_x=agent_x,
        agent_y=agent_y,
    )


def test_each_registered_type_is_listed_once_and_found_by_name(types):
    service = types.service

    assert service.get_all_agent_types() == [types.agent_x, types.agent_y]
    assert service.get_agent_type_by_name("agent_y") is types.agent_y
    assert service.is_agent_type_registered("agent_x")
    assert not service.is_agent_type_registered("missing")
    with pytest.raises(AgentTypeNotFoundError):
        service.get_agent_type_by_name("missing")
