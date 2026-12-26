import pytest

from consortium.framework.agents import (
    BaseAgentCapability,
    BaseAgentHandler,
    CapabilityReference,
)
from consortium.framework.framework_exceptions.agent_handlers_framework_exceptions import (
    DuplicateAgentCapabilityNameError,
    EmptyAgentTypeNameError,
    InvalidCapabilityReferenceError,
    UndeclaredCapabilityReferenceDependencyError,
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


def test_a_handler_can_declare_that_it_has_no_agent_type():
    handler = _define_handler(agent_type=None, capabilities={_Ping})

    assert handler.agent_type is None
    assert handler.capabilities == {"ping": _Ping}


def test_a_handler_keeps_its_references_apart_from_its_own_capabilities():
    reference = CapabilityReference(handler_label="tests.other", include="ls")

    handler = _define_handler(
        agent_type="a",
        extension_dependencies={"tests.other>=1.0"},
        capabilities={_Ping, reference},
    )

    assert handler.capabilities == {"ping": _Ping}
    assert handler.capability_references == {reference}


def test_capability_references_to_the_same_names_are_equal():
    one_name = CapabilityReference(handler_label="tests.other", include="ls")
    set_of_names = CapabilityReference(handler_label="tests.other", include={"ls"})

    assert one_name.include == frozenset({"ls"})
    assert {one_name, set_of_names} == {one_name}
    assert one_name != CapabilityReference(handler_label="tests.other", exclude="ls")


@pytest.mark.parametrize(
    "arguments",
    [
        {"handler_label": ""},
        {"handler_label": "not a label"},
        {"handler_label": 1},
        {"handler_label": "tests.other", "include": "ls", "exclude": "cat"},
        {"handler_label": "tests.other", "include": set()},
        {"handler_label": "tests.other", "include": ""},
        {"handler_label": "tests.other", "include": {"ls", 1}},
        {"handler_label": "tests.other", "include": 1},
        {"handler_label": "tests.other", "exclude": {""}},
        {"handler_label": "tests.other", "exclude": {_Ping}},
    ],
)
def test_an_invalid_capability_reference_cannot_be_created(arguments):
    with pytest.raises(InvalidCapabilityReferenceError):
        CapabilityReference(**arguments)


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
        (
            {
                "agent_type": "a",
                "capabilities": {CapabilityReference(handler_label="tests.other")},
            },
            UndeclaredCapabilityReferenceDependencyError,
        ),
    ],
    ids=[
        "no-agent-type",
        "agent-type-of-wrong-type",
        "empty-agent-type",
        "capabilities-of-wrong-type",
        "duplicate-capability-names",
        "reference-to-an-undeclared-dependency",
    ],
)
def test_an_invalid_declaration_fails_at_class_definition(declaration, error):
    with pytest.raises(error):
        _define_handler(**declaration)


def test_a_subclass_keeps_the_capabilities_and_references_it_does_not_redeclare():
    reference = CapabilityReference(handler_label="tests.other", include="ls")
    base = _define_handler(
        agent_type="a",
        extension_dependencies={"tests.other>=1.0"},
        capabilities={_Ping, reference},
    )

    inheriting = type("_Sub", (base,), {"__module__": __name__, "label": "tests.sub"})
    redeclaring = type(
        "_Sub",
        (base,),
        {"__module__": __name__, "label": "tests.sub", "capabilities": {_AnotherPing}},
    )

    assert inheriting.capabilities == {"ping": _Ping}
    assert inheriting.capability_references == {reference}
    assert redeclaring.capabilities == {"ping": _AnotherPing}
    assert redeclaring.capability_references == frozenset()
