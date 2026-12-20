from pydantic import UUID4, BaseModel, JsonValue

from consortium.api.models.enums import (
    ChannelDelivery,
    ChannelDirection,
    ChannelInboundState,
    ChannelOutboundState,
)


class ChannelModel(BaseModel):
    channel_id: UUID4
    direction: ChannelDirection
    content_type: str
    capacity: int
    delivery: ChannelDelivery
    data: dict[str, JsonValue]
    # None when the channel does not carry that direction.
    outbound_state: ChannelOutboundState | None
    inbound_state: ChannelInboundState | None
    is_attached: bool
    outbound_buffered_bytes: int | None
    inbound_buffered_bytes: int | None
