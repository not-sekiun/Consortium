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


class _DummyCapabilityA(BaseAgentCapability):
    name = "ping"

    async def run_agent_capability(self, **kwargs):
        return None


class _DummyCapabilityDuplicate(BaseAgentCapability):
    name = "ping"

    async def run_agent_capability(self, **kwargs):
        return None


def test_agent_type_indexes_capabilities_by_name():
    class _ValidAgentType(BaseAgentType):
        name = "Test Base Agent Type"
        agent_capabilities = {_DummyCapabilityA}

    agent_type = _ValidAgentType()
    assert agent_type.name == "Test Base Agent Type"
    assert agent_type.agent_capabilities == {"ping": _DummyCapabilityA}


def test_invalid_agent_type_name_type_raises():
    with pytest.raises(AgentTypeConfigurationParameterTypeError):

        class _InvalidAgentType(BaseAgentType):
            name = 123


def test_empty_agent_type_name_raises():
    with pytest.raises(EmptyAgentTypeNameError):

        class _EmptyAgentType(BaseAgentType):
            name = ""


def test_invalid_agent_capabilities_type_raises():
    with pytest.raises(AgentTypeConfigurationParameterTypeError):

        class _InvalidCapabilitiesAgentType(BaseAgentType):
            name = "Valid Agent Type"
            agent_capabilities = [1, 2, 3]


def test_duplicate_agent_capability_names_raise():
    with pytest.raises(DuplicateAgentCapabilityNameError):

        class _DuplicateCapabilitiesAgentType(BaseAgentType):
            name = "Valid Agent Type"
            agent_capabilities = {_DummyCapabilityA, _DummyCapabilityDuplicate}


def test_invalid_listener_type_name_type_raises():
    with pytest.raises(ListenerTypeConfigurationParameterTypeError):

        class _InvalidListenerType(BaseListenerType):
            name = 123


def test_empty_listener_type_name_raises():
    with pytest.raises(EmptyListenerTypeNameError):

        class _EmptyListenerType(BaseListenerType):
            name = ""
