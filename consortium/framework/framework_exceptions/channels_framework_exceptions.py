import uuid

from consortium.framework.framework_exceptions.base_framework_exception import (
    BaseFrameworkError,
)


class ChannelsFrameworkError(BaseFrameworkError):
    """Base exception for all errors that occur within the channels framework."""

    code = "CHANNELS_FRAMEWORK_ERROR"


class ChannelSpecConfigurationError(ChannelsFrameworkError):
    """Base exception for all errors that occur while declaring a channel spec."""

    code = "CHANNEL_SPEC_CONFIGURATION_ERROR"


class InvalidChannelSpecParameterTypeError(ChannelSpecConfigurationError):
    """Raised when a channel spec parameter is not of the expected type."""

    code = "INVALID_CHANNEL_SPEC_PARAMETER_TYPE_ERROR"

    def __init__(self, channel_str: str, parameter_name: str, parameter_type: str):
        super().__init__(
            message=(
                f"Failed to declare the channel '{channel_str}'. The parameter "
                f"'{parameter_name}' must be of type '{parameter_type}'."
            ),
        )


class EmptyChannelSpecNameError(ChannelSpecConfigurationError):
    """Raised when a channel spec is declared with an empty name."""

    code = "EMPTY_CHANNEL_SPEC_NAME_ERROR"

    def __init__(self):
        super().__init__(
            message=(
                "Failed to declare a channel. The name provided in the channel's "
                "declaration cannot be empty."
            ),
        )


class InvalidChannelSpecCapacityError(ChannelSpecConfigurationError):
    """Raised when a channel spec is declared with a capacity that is not positive."""

    code = "INVALID_CHANNEL_SPEC_CAPACITY_ERROR"

    def __init__(self, channel_str: str, capacity: int):
        super().__init__(
            message=(
                f"Failed to declare the channel '{channel_str}'. Its capacity must be "
                f"a positive number of bytes but was {capacity}."
            ),
            detail={"capacity": capacity},
        )


class InvalidChannelSpecDeliveryError(ChannelSpecConfigurationError):
    """Raised when a channel spec is declared with a delivery that its direction does not
    allow."""

    code = "INVALID_CHANNEL_SPEC_DELIVERY_ERROR"

    def __init__(self, channel_str: str, delivery: str, direction: str):
        super().__init__(
            message=(
                f"Failed to declare the channel '{channel_str}'. Its delivery "
                f"'{delivery}' drops messages, which is only allowed on an OUTPUT "
                f"channel, but its direction is {direction}."
            ),
            detail={"delivery": delivery, "direction": direction},
        )


class ChannelMessageTooLargeError(ChannelsFrameworkError):
    """Raised when a message is larger than the capacity of the channel it is sent on."""

    code = "CHANNEL_MESSAGE_TOO_LARGE_ERROR"

    def __init__(self, message_size: int, capacity: int):
        super().__init__(
            message=(
                f"Failed to send a message on a channel. The message is {message_size} "
                f"bytes, which is larger than the channel's capacity of {capacity} "
                f"bytes, so it can never fit."
            ),
            detail={"message_size": message_size, "capacity": capacity},
        )


class ChannelCreditExceededError(ChannelsFrameworkError):
    """Raised when a peer sends a message larger than the credit it has left."""

    code = "CHANNEL_CREDIT_EXCEEDED_ERROR"

    def __init__(self, channel_id: uuid.UUID, message_cost: int, credit: int):
        super().__init__(
            message=(
                f"Failed to send on channel {channel_id}. The message needs "
                f"{message_cost} bytes of credit but only {credit} are left."
            ),
            detail={
                "channel_id": str(channel_id),
                "message_cost": message_cost,
                "credit": credit,
            },
        )


class ChannelDirectionError(ChannelsFrameworkError):
    """Raised when an operation needs a direction the channel does not carry."""

    code = "CHANNEL_DIRECTION_ERROR"

    def __init__(self, channel_id: uuid.UUID, operation: str, direction: str):
        super().__init__(
            message=(
                f"Failed to {operation} on channel {channel_id}. The channel's "
                f"direction is {direction}, which does not allow it."
            ),
            detail={
                "channel_id": str(channel_id),
                "operation": operation,
                "direction": direction,
            },
        )


class ChannelClosedError(ChannelsFrameworkError):
    """Raised when sending in a direction of a channel that is closed or disposed."""

    code = "CHANNEL_CLOSED_ERROR"

    def __init__(self, channel_id: uuid.UUID):
        super().__init__(
            message=(
                f"Failed to send on channel {channel_id}. The sending direction has "
                f"been closed or the channel has been disposed."
            ),
            detail={"channel_id": str(channel_id)},
        )


class ChannelReceiverGoneError(ChannelsFrameworkError):
    """Raised when a client message is sent on a channel whose server-side reader is
    gone or that has been disposed.
    """

    code = "CHANNEL_RECEIVER_GONE_ERROR"

    def __init__(self, channel_id: uuid.UUID):
        super().__init__(
            message=(
                f"Failed to send on channel {channel_id}. Nothing on the server reads "
                f"from it any more."
            ),
            detail={"channel_id": str(channel_id)},
        )


class ChannelPeerDetachedError(ChannelsFrameworkError):
    """Raised when a peer that has detached from a channel is used again."""

    code = "CHANNEL_PEER_DETACHED_ERROR"

    def __init__(self, channel_id: uuid.UUID, operation: str):
        super().__init__(
            message=(
                f"Failed to {operation} on channel {channel_id}. This peer has detached "
                f"from the channel."
            ),
            detail={"channel_id": str(channel_id), "operation": operation},
        )
