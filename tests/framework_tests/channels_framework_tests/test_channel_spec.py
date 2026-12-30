import pytest

from consortium.framework.channels import (
    CHANNEL_BUFFER_MEMORY_LIMIT,
    ChannelContentType,
    ChannelDelivery,
    ChannelDirection,
    ChannelSpec,
)
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    EmptyChannelSpecNameError,
    InvalidChannelSpecCapacityError,
    InvalidChannelSpecDeliveryError,
    InvalidChannelSpecParameterTypeError,
)


def test_a_spec_defaults_to_reliable_plain_text_at_the_default_capacity():
    spec = ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT)

    assert spec.name == "stdout"
    assert spec.direction is ChannelDirection.OUTPUT
    assert spec.content_type is ChannelContentType.TEXT
    assert spec.capacity == CHANNEL_BUFFER_MEMORY_LIMIT
    assert spec.delivery is ChannelDelivery.RELIABLE


def test_enum_values_given_as_strings_are_normalized():
    spec = ChannelSpec(
        name="shell",
        direction="BIDIRECTIONAL",
        content_type="TERMINAL",
        delivery="RELIABLE",
    )

    assert spec.direction is ChannelDirection.BIDIRECTIONAL
    assert spec.content_type is ChannelContentType.TERMINAL
    assert spec.delivery is ChannelDelivery.RELIABLE


def test_an_empty_name_is_rejected():
    with pytest.raises(EmptyChannelSpecNameError):
        ChannelSpec(name="", direction=ChannelDirection.OUTPUT)


@pytest.mark.parametrize(
    "parameters",
    [
        {"name": 1},
        {"content_type": "text/plain"},
        {"direction": "SIDEWAYS"},
        {"delivery": "SOMETIMES"},
        {"capacity": "1024"},
        {"capacity": True},
    ],
)
def test_a_parameter_of_the_wrong_type_is_rejected(parameters):
    arguments = {"name": "stdout", "direction": ChannelDirection.OUTPUT, **parameters}

    with pytest.raises(InvalidChannelSpecParameterTypeError):
        ChannelSpec(**arguments)


@pytest.mark.parametrize("capacity", [0, -1])
def test_a_capacity_that_is_not_positive_is_rejected(capacity):
    with pytest.raises(InvalidChannelSpecCapacityError):
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT, capacity=capacity)


# Input that is dropped would be lost without the operator noticing.
@pytest.mark.parametrize(
    "direction", [ChannelDirection.INPUT, ChannelDirection.BIDIRECTIONAL]
)
def test_latest_delivery_is_rejected_on_a_channel_that_takes_input(direction):
    with pytest.raises(InvalidChannelSpecDeliveryError):
        ChannelSpec(name="keys", direction=direction, delivery=ChannelDelivery.LATEST)


def test_to_json_reports_the_declaration():
    spec = ChannelSpec(
        name="download",
        direction=ChannelDirection.INPUT,
        content_type="BINARY",
        capacity=4096,
    )

    assert spec.to_json() == {
        "name": "download",
        "direction": "INPUT",
        "content_type": "BINARY",
        "capacity": 4096,
        "delivery": "RELIABLE",
    }
