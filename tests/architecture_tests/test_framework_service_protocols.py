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


# What a caller depends on: how it can pass each argument, and whether it must.
def _call_shape(method) -> tuple:
    return (
        inspect.iscoroutinefunction(method),
        [
            (name, parameter.kind, parameter.default is inspect.Parameter.empty)
            for name, parameter in inspect.signature(
                method, annotation_format=Format.FORWARDREF
            ).parameters.items()
        ],
    )


@pytest.mark.parametrize(("container", "protocol"), CONTAINERS)
def test_extensions_get_the_services_that_the_framework_declares(container, protocol):
    assert {field.name for field in fields(container)} == set(
        _service_protocols(container_protocol=protocol)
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
            assert _call_shape(method=implemented) == _call_shape(method=declared), name
