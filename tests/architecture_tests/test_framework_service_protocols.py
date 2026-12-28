"""The server's services match the protocols that the framework documents them with.

A type checker cannot tell: the decorator on the service methods hides their signatures.
"""

import inspect
from annotationlib import Format
from dataclasses import fields

import pytest

from consortium.framework.services import (
    AgentCapabilityServicesProtocol,
    AgentGeneratorServicesProtocol,
    ExtensionHttpAuthProtocol,
    ExtensionServicesProtocol,
    ListenerServicesProtocol,
)
from consortium.server.server_services import (
    AgentCapabilityServices,
    AgentGeneratorServices,
    ExtensionServices,
    ListenerServices,
)
from consortium.server.services.extension_app_service import ExtensionHttpAuth

CONTAINERS = [
    (ExtensionServices, ExtensionServicesProtocol),
    (AgentGeneratorServices, AgentGeneratorServicesProtocol),
    (AgentCapabilityServices, AgentCapabilityServicesProtocol),
    (ListenerServices, ListenerServicesProtocol),
]


# The protocol of each service, by the name of its attribute on `self.services`.
def _service_protocols(container_protocol: type) -> dict[str, type]:
    return {
        name: inspect.signature(member.fget).return_annotation
        for name, member in inspect.getmembers(container_protocol)
        if isinstance(member, property)
    }


IMPLEMENTATIONS = {
    (field.type, _service_protocols(container_protocol=protocol)[field.name])
    for container, protocol in CONTAINERS
    for field in fields(container)
} | {(ExtensionHttpAuth, ExtensionHttpAuthProtocol)}


def _parameters(method) -> list[inspect.Parameter]:
    signature = inspect.signature(method, annotation_format=Format.FORWARDREF)
    return list(signature.parameters.values())


# Compares what a caller depends on: how it can pass each argument, and what happens when
# it does not. A protocol shows a default that only the server can name as `...`.
def _assert_called_the_same_way(implemented, declared) -> None:
    name = declared.__qualname__
    assert inspect.iscoroutinefunction(implemented) == inspect.iscoroutinefunction(
        declared
    ), name
    implemented_parameters = _parameters(method=implemented)
    declared_parameters = _parameters(method=declared)
    assert [(p.name, p.kind) for p in implemented_parameters] == [
        (p.name, p.kind) for p in declared_parameters
    ], name
    for ours, theirs in zip(implemented_parameters, declared_parameters, strict=True):
        if theirs.default is ...:
            assert ours.default is not inspect.Parameter.empty, f"{name}: {ours.name}"
        else:
            assert ours.default == theirs.default, f"{name}: {ours.name}"


@pytest.mark.parametrize(("container", "protocol"), CONTAINERS)
def test_extensions_get_the_services_that_the_framework_declares(container, protocol):
    assert {field.name for field in fields(container)} == set(
        _service_protocols(container_protocol=protocol)
    )
    for name, declared in inspect.getmembers(protocol, inspect.isfunction):
        if name.startswith("_for_"):
            _assert_called_the_same_way(
                implemented=getattr(container, name), declared=declared
            )


@pytest.mark.parametrize(
    ("service", "protocol"),
    sorted(IMPLEMENTATIONS, key=lambda pair: pair[0].__name__),
    ids=lambda cls: cls.__name__,
)
def test_a_service_is_called_the_way_its_protocol_declares(service, protocol):
    assert protocol in service.__mro__
    assert not service.__abstractmethods__
    for name in protocol.__abstractmethods__:
        declared = inspect.getattr_static(protocol, name)
        implemented = inspect.getattr_static(service, name)
        if isinstance(declared, property):
            assert not inspect.isfunction(implemented), name
        else:
            _assert_called_the_same_way(implemented=implemented, declared=declared)
