from typing import get_type_hints

from pydantic import BaseModel, JsonValue, StrictInt, ValidationError

from consortium.api.models.enums import (
    ChannelContentType,
    ChannelDelivery,
    ChannelDirection,
)
from consortium.framework._core.utils import resolve_validation_error_parameter
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    EmptyChannelSpecNameError,
    InvalidChannelSpecCapacityError,
    InvalidChannelSpecDeliveryError,
    InvalidChannelSpecParameterTypeError,
)

# The default number of message bytes a channel buffers per direction before the sender
# is back-pressured. Sized for a working set of roughly 32 messages of 64 KiB.
CHANNEL_BUFFER_MEMORY_LIMIT = 2 * 1024 * 1024


class _ChannelSpecParametersModel(BaseModel):
    name: str
    direction: ChannelDirection
    content_type: ChannelContentType
    capacity: StrictInt
    delivery: ChannelDelivery


class ChannelSpec:
    """An inert description of a channel: what travels on it, which way and how.

    A spec holds no buffers and has no identity of its own. Opening it through the
    channels service creates a live `OpenChannel`. A capability declares a class level
    set of specs, which the server opens for every task the capability runs.

    Undrained `RELIABLE` channels block their sender once `capacity` bytes are buffered.
    `LATEST` channels never do: a message replaces the one before it if that is still
    unread. They suit output where only the present matters, such as a live screen or a
    status, and can only be `OUTPUT` channels.

    Attributes:
        name: The key the declarer uses for the channel, unique within a capability.
            It is a label, not part of the open channel's identity.
        direction: Whether the channel carries messages to the client (OUTPUT), from
            the client (INPUT) or both (BIDIRECTIONAL).
        content_type: What the messages hold. The server never decodes a channel, so
            this describes the data and does not guarantee it.
        capacity: The most message bytes buffered per direction. A message costs its
            length in bytes, and at least one byte.
        delivery: What happens to messages the client has not read yet.
    """

    def __init__(
        self,
        name: str,
        direction: ChannelDirection,
        content_type: ChannelContentType = ChannelContentType.TEXT,
        capacity: int = CHANNEL_BUFFER_MEMORY_LIMIT,
        delivery: ChannelDelivery = ChannelDelivery.RELIABLE,
    ):
        """Declare a channel.

        Args:
            name: The key the declarer uses for the channel.
            direction: Which way messages travel. Accepted as its string value and
                normalized to the enum.
            content_type: What the messages hold. Accepted as its string value and
                normalized to the enum.
            capacity: The most message bytes buffered per direction. Must be positive.
            delivery: What happens to messages the client has not read yet. Accepted as
                its string value and normalized to the enum.

        Raises:
            InvalidChannelSpecParameterTypeError: If a parameter is not of the expected
                type.
            EmptyChannelSpecNameError: If the name is empty.
            InvalidChannelSpecCapacityError: If the capacity is not positive.
            InvalidChannelSpecDeliveryError: If the delivery is `LATEST` and the
                direction is not `OUTPUT`.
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
        if (
            parameters.delivery is ChannelDelivery.LATEST
            and parameters.direction is not ChannelDirection.OUTPUT
        ):
            raise InvalidChannelSpecDeliveryError(
                channel_str=parameters.name,
                delivery=parameters.delivery,
                direction=parameters.direction,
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
            "content_type": str(self.content_type),
            "capacity": self.capacity,
            "delivery": str(self.delivery),
        }
