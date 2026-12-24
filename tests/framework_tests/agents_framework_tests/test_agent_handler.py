import pytest

from consortium.framework.agents import BaseAgentCapability, BaseAgentHandler
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    DuplicateAgentCapabilityNameError,
    EmptyAgentTypeNameError,
)
from consortium.framework.framework_exceptions.extensions_framework_exceptions import (
    InvalidExtensionConfigurationParameterTypeError,
    MissingExtensionConfigurationParameterError,
)


class _Ping(BaseAgentCapability):
    name = "ping"


class _AnotherPing(BaseAgentCapability):
    name = "ping"


def _define_handler(**declaration) -> type[BaseAgentHandler]:
    return type(
        "_Handler",
        (BaseAgentHandler,),
        {"__module__": __name__, "label": "tests.handler", **declaration},
    )


def test_a_handler_indexes_its_capabilities_by_name():
    assert _define_handler(agent_type="a", capabilities={_Ping}).capabilities == {
        "ping": _Ping
    }
    assert _define_handler(agent_type="a").capabilities == {}


# A handler is validated when its class is defined, so a bad declaration fails at import
# rather than when an agent first needs it.
@pytest.mark.parametrize(
    ("declaration", "error"),
    [
        ({}, MissingExtensionConfigurationParameterError),
        ({"agent_type": 123}, InvalidExtensionConfigurationParameterTypeError),
        ({"agent_type": ""}, EmptyAgentTypeNameError),
        (
            {"agent_type": "a", "capabilities": {1}},
            InvalidExtensionConfigurationParameterTypeError,
        ),
        (
            {"agent_type": "a", "capabilities": {_Ping, _AnotherPing}},
            DuplicateAgentCapabilityNameError,
        ),
    ],
    ids=[
        "no-agent-type",
        "agent-type-of-wrong-type",
        "empty-agent-type",
        "capabilities-of-wrong-type",
        "duplicate-capability-names",
    ],
)
def test_an_invalid_declaration_fails_at_class_definition(declaration, error):
    with pytest.raises(error):
        _define_handler(**declaration)
