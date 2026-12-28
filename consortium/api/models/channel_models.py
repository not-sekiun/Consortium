from typing import Annotated, Literal

from pydantic import UUID4, BaseModel, ConfigDict, Field, JsonValue

from consortium.api.models.enums import (
    ChannelContentType,
    ChannelDelivery,
    ChannelDirection,
    ChannelInboundState,
    ChannelOutboundState,
)


class ChannelSpecModel(BaseModel):
    name: str
    direction: ChannelDirection
    content_type: ChannelContentType
    capacity: int
    delivery: ChannelDelivery


# A task's handle on a channel the server opened for its capability.
class TaskChannelModel(BaseModel):
    channel_id: UUID4
    direction: ChannelDirection
    content_type: ChannelContentType


class ChannelModel(BaseModel):
    channel_id: UUID4
    direction: ChannelDirection
    content_type: ChannelContentType
    capacity: int
    delivery: ChannelDelivery
    data: dict[str, JsonValue]
    # None when the channel does not carry that direction.
    outbound_state: ChannelOutboundState | None
    inbound_state: ChannelInboundState | None
    is_attached: bool
    outbound_buffered_bytes: int | None
    inbound_buffered_bytes: int | None


# Control messages of the channels websocket (`/api/ws/channels/{channel_id}`). They
# travel as text messages, beside the binary messages that carry the channel's data.


class ChannelCreditMessageModel(BaseModel):
    """Allow the other side to send `bytes` more bytes of messages.

    Sent by whoever receives messages: the server for a client's input, the client for
    the server's output. Credit adds up, and `channel_message_cost` says what a message
    uses of it.
    """

    model_config = ConfigDict(extra="forbid")

    type: Literal["credit"] = "credit"
    bytes: int = Field(gt=0)


class ChannelEndMessageModel(BaseModel):
    """End the client's input. Sent by the client, after its last message."""

    model_config = ConfigDict(extra="forbid")

    type: Literal["end"] = "end"


ClientChannelControlMessageModel = Annotated[
    ChannelCreditMessageModel | ChannelEndMessageModel,
    Field(discriminator="type"),
]


def channel_message_cost(message: bytes) -> int:
    """Return the credit a message uses: its length in bytes, and at least 1."""
    return max(len(message), 1)
