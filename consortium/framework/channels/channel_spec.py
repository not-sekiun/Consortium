from enum import StrEnum
from typing import get_type_hints

from pydantic import BaseModel, JsonValue, StrictInt, ValidationError

from consortium.framework._core.utils import resolve_validation_error_parameter
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    EmptyChannelSpecNameError,
    InvalidChannelSpecCapacityError,
    InvalidChannelSpecParameterTypeError,
)

# The default number of message bytes a channel buffers per direction before the sender
# is back-pressured. Sized for a working set of roughly 32 messages of 64 KiB.
CHANNEL_BUFFER_MEMORY_LIMIT = 2 * 1024 * 1024


class ChannelDirection(StrEnum):
    """Which way messages travel on a channel.

    OUTPUT carries messages the server sends to the client. INPUT carries messages the
    client sends to the server. BIDIRECTIONAL carries both, on one socket.
    """

    OUTPUT = "OUTPUT"
    INPUT = "INPUT"
    BIDIRECTIONAL = "BIDIRECTIONAL"

    @property
    def has_outbound(self) -> bool:
        """Whether the server sends messages to the client in this direction."""
        return self in (ChannelDirection.OUTPUT, ChannelDirection.BIDIRECTIONAL)

    @property
    def has_inbound(self) -> bool:
        """Whether the client sends messages to the server in this direction."""
        return self in (ChannelDirection.INPUT, ChannelDirection.BIDIRECTIONAL)


class ChannelDelivery(StrEnum):
    """How a channel behaves when its buffer is full.

    RELIABLE blocks the sender until there is space, so no message is dropped while a
    peer is attached.
    """

    RELIABLE = "RELIABLE"


class _ChannelSpecParametersModel(BaseModel):
    name: str
    direction: ChannelDirection
    content_type: str
    capacity: StrictInt
    delivery: ChannelDelivery


class ChannelSpec:
    """An inert description of a channel: what travels on it, which way and how.

    A spec holds no buffers and has no identity of its own. Opening it through the
    channels service creates a live `OpenChannel`. A capability declares a class level
    set of specs, which the server opens for every task the capability runs.

    Undrained `RELIABLE` channels block their sender once `capacity` bytes are buffered.

    Attributes:
        name: The key the declarer uses for the channel, unique within a capability.
            It is a label, not part of the open channel's identity.
        direction: Whether the channel carries messages to the client (OUTPUT), from
            the client (INPUT) or both (BIDIRECTIONAL).
        content_type: The MIME type of each message. Carried through untouched: the
            server never decodes a channel, so this describes the data and does not
            guarantee it.
        capacity: The most message bytes buffered per direction. A message costs its
            length in bytes, and at least one byte.
        delivery: What happens when a direction's buffer is full.
    """

    def __init__(
        self,
        name: str,
        direction: ChannelDirection,
        content_type: str = "text/plain",
        capacity: int = CHANNEL_BUFFER_MEMORY_LIMIT,
        delivery: ChannelDelivery = ChannelDelivery.RELIABLE,
    ):
        """Declare a channel.

        Args:
            name: The key the declarer uses for the channel.
            direction: Which way messages travel. Accepted as its string value and
                normalized to the enum.
            content_type: The MIME type of each message.
            capacity: The most message bytes buffered per direction. Must be positive.
            delivery: What happens when a direction's buffer is full. Accepted as its
                string value and normalized to the enum.

        Raises:
            InvalidChannelSpecParameterTypeError: If a parameter is not of the expected
                type.
            EmptyChannelSpecNameError: If the name is empty.
            InvalidChannelSpecCapacityError: If the capacity is not positive.
        """
        try:
            parameters = _ChannelSpecParametersModel(
                name=name,
                direction=direction,
                content_type=content_type,
                capacity=capacity,
                delivery=delivery,
            )
        except ValidationError as exc:
            parameter_name, parameter_type = resolve_validation_error_parameter(
                exc=exc,
                parameter_types=get_type_hints(_ChannelSpecParametersModel),
            )
            raise InvalidChannelSpecParameterTypeError(
                channel_str=str(name),
                parameter_name=parameter_name,
                parameter_type=parameter_type,
            ) from None

        if not parameters.name:
            raise EmptyChannelSpecNameError()
        if parameters.capacity <= 0:
            raise InvalidChannelSpecCapacityError(
                channel_str=parameters.name,
                capacity=parameters.capacity,
            )

        self.name = parameters.name
        # Taken off the validated model so values given as strings are normalized:
        # everything downstream only ever sees the enums.
        self.direction = parameters.direction
        self.content_type = parameters.content_type
        self.capacity = parameters.capacity
        self.delivery = parameters.delivery

    def __str__(self) -> str:
        return f"{self.name} ({self.direction})"

    def __repr__(self) -> str:
        return (
            f"ChannelSpec("
            f"name={self.name!r}, "
            f"direction={self.direction!r}, "
            f"content_type={self.content_type!r}, "
            f"capacity={self.capacity!r}, "
            f"delivery={self.delivery!r}"
            f")"
        )

    def to_json(self) -> dict[str, JsonValue]:
        """Convert the channel spec to a JSON serializable dictionary.

        Returns:
            The JSON serializable dictionary representation of the channel spec.
        """
        return {
            "name": self.name,
            "direction": str(self.direction),
            "content_type": self.content_type,
            "capacity": self.capacity,
            "delivery": str(self.delivery),
        }
