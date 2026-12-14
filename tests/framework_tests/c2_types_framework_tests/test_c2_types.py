from types import SimpleNamespace

import pytest

from consortium.framework._core.framework_exceptions.c2_types_framework_exceptions import (
    AgentTypeConfigurationParameterTypeError,
    DuplicateAgentCapabilityNameError,
    EmptyAgentTypeNameError,
    EmptyListenerTypeNameError,
    ListenerTypeConfigurationParameterTypeError,
)
from consortium.framework.agents.base_agent_capability import BaseAgentCapability
from consortium.framework.agents.base_agent_type import BaseAgentType
from consortium.framework.listeners.base_listener_type import BaseListenerType


class _Ping(BaseAgentCapability):
    name = "ping"


class _AnotherPing(BaseAgentCapability):
    name = "ping"


def test_agent_type_indexes_capabilities_by_name():
    class _ValidAgentType(BaseAgentType):
        name = "Test Base Agent Type"
        agent_capabilities = {_Ping}

    agent_type = _ValidAgentType()

    assert agent_type.name == "Test Base Agent Type"
    assert agent_type.agent_capabilities == {"ping": _Ping}


# A C2 type is validated when its class is defined, so a bad declaration fails at import
# rather than when the server first uses it.
@pytest.mark.parametrize(
    ("base", "declaration", "error"),
    [
        (BaseAgentType, {"name": 123}, AgentTypeConfigurationParameterTypeError),
        (BaseAgentType, {"name": ""}, EmptyAgentTypeNameError),
        (
            BaseAgentType,
            {"name": "Valid Agent Type", "agent_capabilities": [1, 2, 3]},
            AgentTypeConfigurationParameterTypeError,
        ),
        (
            BaseAgentType,
            {"name": "Valid Agent Type", "agent_capabilities": {_Ping, _AnotherPing}},
            DuplicateAgentCapabilityNameError,
        ),
        (BaseListenerType, {"name": 123}, ListenerTypeConfigurationParameterTypeError),
        (BaseListenerType, {"name": ""}, EmptyListenerTypeNameError),
    ],
    ids=[
        "agent-type-name-type",
        "agent-type-empty-name",
        "agent-capabilities-type",
        "duplicate-capability-names",
        "listener-type-name-type",
        "listener-type-empty-name",
    ],
)
def test_an_invalid_declaration_fails_at_class_definition(base, declaration, error):
    with pytest.raises(error):
        type("_InvalidType", (base,), dict(declaration))


def test_listener_type_computes_compatible_agent_types_from_bound_services():
    class _HttpListenerType(BaseListenerType):
        name = "http"

    listener_type = _HttpListenerType()
    # Unbound repr never raises; accessing live compatibility requires bound services.
    assert repr(listener_type) == (
        "ListenerType(name='http', registered_compatible_agent_types='unbound')"
    )
    with pytest.raises(RuntimeError):
        _ = listener_type.registered_compatible_agent_types
    with pytest.raises(RuntimeError):
        listener_type.to_json()

    compatible = ["agent_a"]
    listener_type._services = SimpleNamespace(
        c2_types_service=SimpleNamespace(
            get_compatible_agent_type_names=lambda listener_type_name: (
                list(compatible) if listener_type_name == "http" else []
            )
        )
    )

    assert listener_type.registered_compatible_agent_types == ["agent_a"]
    assert listener_type.to_json() == {
        "name": "http",
        "registered_compatible_agent_types": ["agent_a"],
    }
    assert repr(listener_type) == (
        "ListenerType(name='http', registered_compatible_agent_types=['agent_a'])"
    )

    compatible.append("agent_b")
    assert listener_type.registered_compatible_agent_types == ["agent_a", "agent_b"]
    assert listener_type.to_json()["registered_compatible_agent_types"] == [
        "agent_a",
        "agent_b",
    ]
