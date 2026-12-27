from pydantic import UUID4, BaseModel, JsonValue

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
