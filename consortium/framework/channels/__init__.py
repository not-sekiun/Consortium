"""The channels framework provides typed message queues between server-side code and an
attached client.

A [`ChannelSpec`][consortium.framework.channels.ChannelSpec] describes what travels on
a channel, which way and how. Opening a spec through the channels service creates an
[`OpenChannel`][consortium.framework.channels.OpenChannel], the server-side end, which a
client attaches to over the channels websocket as its
[`ChannelPeer`][consortium.framework.channels.ChannelPeer]. Each message is delivered
whole and in order. A channel says nothing about what it is for: the code that opens it
tells its clients what each channel id means.
"""

from consortium.api.models.enums import (
    ChannelContentType,
    ChannelDelivery,
    ChannelDirection,
    ChannelInboundState,
    ChannelOutboundState,
)
from consortium.framework._core.memory_bounded_buffer import END_OF_STREAM
from consortium.framework.channels.channel_spec import (
    CHANNEL_BUFFER_MEMORY_LIMIT,
    ChannelSpec,
)
from consortium.framework.channels.open_channel import ChannelPeer, OpenChannel

__all__ = [
    "CHANNEL_BUFFER_MEMORY_LIMIT",
    "END_OF_STREAM",
    "ChannelContentType",
    "ChannelDelivery",
    "ChannelDirection",
    "ChannelInboundState",
    "ChannelOutboundState",
    "ChannelPeer",
    "ChannelSpec",
    "OpenChannel",
]
