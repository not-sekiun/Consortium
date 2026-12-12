from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from consortium.framework.agents.base_agent_type import BaseAgentType
from consortium.framework.listeners.base_listener_type import BaseListenerType
from consortium.server.exceptions.service_exceptions.c2_types_service_exceptions import (
    AgentTypeNotFoundError,
    ListenerTypeNotFoundError,
)
from consortium.server.services.c2_types_service import C2TypesService

# The C2 type queries over a fixed set of registered profiles. How profiles get there,
# how loading resolves agent type references, and how compatible agent types follow
# loads and unloads, is covered on real profiles in test_c2_profiles_services.py.


class _ListenerTypeA(BaseListenerType):
    name = "type_a"


class _ListenerTypeB(BaseListenerType):
    name = "type_b"


# Real agent types have no `compatible_listener_types`: compatibility is declared by the
# agent template, so a query reading it off the agent type would raise.
class _AgentTypeX(BaseAgentType):
    name = "agent_x"
    agent_capabilities = set()


class _AgentTypeY(BaseAgentType):
    name = "agent_y"
    agent_capabilities = set()


@pytest.fixture
def types():
    listener_a, listener_b = _ListenerTypeA(), _ListenerTypeB()
    agent_x, agent_y = _AgentTypeX(), _AgentTypeY()

    def _agent(agent_type, compatible):
        return SimpleNamespace(
            agent_type=agent_type,
            agent_template=SimpleNamespace(compatible_listener_types=compatible),
        )

    # The same listener type registered by two profiles.
    listener_profiles = [
        SimpleNamespace(listener_type=listener_a),
        SimpleNamespace(listener_type=listener_a),
        SimpleNamespace(listener_type=listener_b),
    ]
    # agent_x is declared by two templates with overlapping compatible listener types.
    # agent_y also declares a listener type no loaded listener profile has.
    agent_profiles = [
        _agent(agent_x, {"type_a", "type_b"}),
        _agent(agent_x, {"type_a"}),
        _agent(agent_y, {"type_b", "type_unloaded"}),
    ]
    listener_kind, agent_kind = MagicMock(), MagicMock()
    registry = MagicMock(spec=["get_extensions"])
    registry.get_extensions.side_effect = lambda kind: {
        listener_kind: listener_profiles,
        agent_kind: agent_profiles,
    }[kind]
    return SimpleNamespace(
        service=C2TypesService(
            extension_registry=registry,
            listener_profile_kind=listener_kind,
            agent_profile_kind=agent_kind,
        ),
        listener_a=listener_a,
        listener_b=listener_b,
        agent_x=agent_x,
        agent_y=agent_y,
    )


def test_each_registered_type_is_listed_once_and_found_by_name(types):
    service = types.service

    assert service.get_all_listener_types() == [types.listener_a, types.listener_b]
    assert service.get_all_agent_types() == [types.agent_x, types.agent_y]
    assert service.get_listener_type_by_name("type_b") is types.listener_b
    assert service.get_agent_type_by_name("agent_y") is types.agent_y
    assert service.is_listener_type_registered("type_a")
    assert service.is_agent_type_registered("agent_x")
    assert not service.is_listener_type_registered("missing")
    assert not service.is_agent_type_registered("missing")
    with pytest.raises(ListenerTypeNotFoundError):
        service.get_listener_type_by_name("missing")
    with pytest.raises(AgentTypeNotFoundError):
        service.get_agent_type_by_name("missing")


@pytest.mark.parametrize(
    ("agent_type", "compatible"),
    [
        ("agent_x", ["type_a", "type_b"]),
        ("agent_y", ["type_b", "type_unloaded"]),
        ("missing", []),
    ],
)
def test_compatible_listener_types_join_every_template_declaring_the_agent_type(
    types, agent_type, compatible
):
    result = types.service.get_compatible_listener_types_from_agent_type_name(
        agent_type
    )

    assert sorted(result) == compatible


@pytest.mark.parametrize(
    ("listener_type", "compatible"),
    [
        ("type_a", ["agent_x"]),
        ("type_b", ["agent_x", "agent_y"]),
        ("type_unloaded", ["agent_y"]),
        ("missing", []),
    ],
)
def test_compatible_agent_types_of_a_listener_type_are_named_once_in_load_order(
    types, listener_type, compatible
):
    # agent_x declares type_a through both of its templates. The answer comes from the
    # loaded agent profiles alone, so a listener type with no loaded listener profile
    # still gets the agent types that declare it, as its live listeners need.
    assert types.service.get_compatible_agent_type_names(listener_type) == compatible


@pytest.mark.parametrize(
    ("agent_type", "listener_type", "compatible"),
    [
        ("agent_x", "type_a", True),
        ("agent_x", "type_b", True),
        ("agent_y", "type_a", False),
    ],
)
def test_types_are_compatible_when_a_template_declares_the_listener_type_name(
    types, agent_type, listener_type, compatible
):
    assert types.service.are_c2_types_compatible(agent_type, listener_type) is (
        compatible
    )


@pytest.mark.parametrize(
    ("agent_type", "listener_type", "error"),
    [
        ("missing", "type_a", AgentTypeNotFoundError),
        ("agent_x", "missing", ListenerTypeNotFoundError),
    ],
)
def test_compatibility_of_an_unregistered_type_is_an_error(
    types, agent_type, listener_type, error
):
    with pytest.raises(error):
        types.service.are_c2_types_compatible(agent_type, listener_type)
