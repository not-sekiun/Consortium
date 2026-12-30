import asyncio
import uuid
from collections.abc import AsyncIterator

from pydantic import JsonValue

from consortium.api.models.channel_models import channel_message_cost
from consortium.api.models.enums import (
    ChannelDelivery,
    ChannelInboundState,
    ChannelOutboundState,
)
from consortium.framework._core.memory_bounded_buffer import END_OF_STREAM
from consortium.framework.channels._channel_buffer import ChannelBuffer
from consortium.framework.channels.channel_spec import ChannelSpec
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelClosedError,
    ChannelCreditExceededError,
    ChannelDirectionError,
    ChannelPeerDetachedError,
    ChannelReceiverGoneError,
)


class OpenChannel:
    """A live channel and its server-side end.

    Opened from a `ChannelSpec` through the channels service, which assigns its
    `channel_id`. A client reaches it as the channel's peer through the channels
    websocket. Only the sender of a direction ends it: the server ends the outbound
    direction with `close()`, the client ends the inbound direction by saying so.
    Disposal ends the whole channel. Its opener does it through the
    channels service, which also disposes a channel by itself once it is finished.

    Attributes:
        channel_id: The server-assigned identifier of the channel.
        spec: The spec the channel was opened from.
        data: Free-form metadata set by the opener. The framework never interprets
            it.
    """

    def __init__(self, spec: ChannelSpec, data: dict[str, JsonValue]):
        """Create a channel from a spec. Channels are opened through the channels
        service, which registers them so a peer can attach.

        Args:
            spec: The spec to open.
            data: Free-form metadata to carry with the channel.
        """
        self.channel_id = uuid.uuid4()
        self.spec = spec
        self.data = data
        self._outbound = (
            ChannelBuffer(capacity=spec.capacity)
            if spec.direction.has_outbound
            else None
        )
        self._inbound = (
            ChannelBuffer(capacity=spec.capacity)
            if spec.direction.has_inbound
            else None
        )
        self._outbound_closed = False
        self._inbound_closed = False
        self._receiver_gone = asyncio.Event()
        self._disposed = asyncio.Event()
        self._peer: ChannelPeer | None = None

    def __str__(self) -> str:
        return f"'{self.spec.name}' ({self.channel_id})"

    def __repr__(self) -> str:
        return (
            f"OpenChannel("
            f"channel_id={self.channel_id!r}, "
            f"spec={self.spec!r}, "
            f"data={self.data!r}"
            f")"
        )

    @property
    def outbound_state(self) -> ChannelOutboundState | None:
        """The state of the server to client direction, or `None` if the channel does
        not carry one."""
        if self._outbound is None:
            return None
        if not self._outbound_closed:
            return ChannelOutboundState.OPEN
        if self._outbound.empty():
            return ChannelOutboundState.DRAINED
        return ChannelOutboundState.CLOSED

    @property
    def inbound_state(self) -> ChannelInboundState | None:
        """The state of the client to server direction, or `None` if the channel does
        not carry one."""
        if self._inbound is None:
            return None
        if self._receiver_gone.is_set():
            return ChannelInboundState.RECEIVER_GONE
        if self._inbound_closed:
            return ChannelInboundState.CLOSED
        return ChannelInboundState.OPEN

    @property
    def outbound_buffered_bytes(self) -> int | None:
        """Message bytes waiting for the client, or `None` if the channel carries no
        server to client direction."""
        return None if self._outbound is None else self._outbound.buffered_bytes

    @property
    def inbound_buffered_bytes(self) -> int | None:
        """Message bytes waiting for the server, or `None` if the channel carries no
        client to server direction."""
        return None if self._inbound is None else self._inbound.buffered_bytes

    @property
    def is_disposed(self) -> bool:
        """Whether the channel has been disposed."""
        return self._disposed.is_set()

    @property
    def is_attached(self) -> bool:
        """Whether a peer is attached to the channel."""
        return self._peer is not None

    @property
    def has_work_left(self) -> bool:
        """Whether any direction the channel carries can still carry a message: an
        outbound direction that is not drained, or an inbound direction that is open."""
        if self.is_disposed:
            return False
        outbound_left = self.outbound_state in (
            ChannelOutboundState.OPEN,
            ChannelOutboundState.CLOSED,
        )
        inbound_left = self.inbound_state is ChannelInboundState.OPEN
        return outbound_left or inbound_left

    def to_json(self) -> dict[str, JsonValue]:
        """Convert the channel's metadata to a JSON serializable dictionary.

        Returns:
            The channel's ID, its spec less its name, its data, the state of each
            direction, whether a peer is attached and the bytes buffered per direction.
        """
        return {
            "channel_id": str(self.channel_id),
            "direction": str(self.spec.direction),
            "content_type": str(self.spec.content_type),
            "capacity": self.spec.capacity,
            "delivery": str(self.spec.delivery),
            "data": self.data,
            "outbound_state": None
            if self.outbound_state is None
            else str(self.outbound_state),
            "inbound_state": None
            if self.inbound_state is None
            else str(self.inbound_state),
            "is_attached": self.is_attached,
            "outbound_buffered_bytes": self.outbound_buffered_bytes,
            "inbound_buffered_bytes": self.inbound_buffered_bytes,
        }

    async def put(self, message: bytes | bytearray) -> bool:
        """Send one message to the client.

        On a `RELIABLE` channel, blocks while the outbound buffer is full. On a `LATEST`
        channel, never waits for the client and replaces the message before it if that is
        still unread.

        Args:
            message: The message. A bytearray is copied.

        Returns:
            Whether the message replaced one that the client will now never get. Always
            `False` on a `RELIABLE` channel. A sender whose messages build on each other
            has to send a complete one after that.

        Raises:
            ChannelDirectionError: If the channel carries no server to client direction.
            ChannelClosedError: If the outbound direction is closed or the channel is
                disposed, including while waiting for space.
            ChannelMessageTooLargeError: If the message is larger than the channel's
                capacity.
        """
        if self._outbound is None:
            raise ChannelDirectionError(
                channel_id=self.channel_id,
                operation="put",
                direction=self.spec.direction,
            )
        if self.is_disposed or self._outbound_closed:
            raise ChannelClosedError(channel_id=self.channel_id)
        try:
            if self.spec.delivery is ChannelDelivery.LATEST:
                has_replaced = await self._outbound.replace(entry=message)
            else:
                await self._outbound.put(entry=message)
                has_replaced = False
        except asyncio.QueueShutDown:
            raise ChannelClosedError(channel_id=self.channel_id) from None
        # Disposal marks the channel before its buffers are shut down, so a put woken
        # in between lands in a buffer about to be discarded.
        if self.is_disposed:
            raise ChannelClosedError(channel_id=self.channel_id)
        return has_replaced

    async def get(self) -> bytes | END_OF_STREAM:
        """Receive the next message the client sent.

        Blocks until a message is available.

        Returns:
            The next message, or `END_OF_STREAM` once the client has closed its
            direction and every buffered message has been received, or once the channel
            is disposed.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
        """
        if self._inbound is None:
            raise ChannelDirectionError(
                channel_id=self.channel_id,
                operation="get",
                direction=self.spec.direction,
            )
        if self.is_disposed:
            return END_OF_STREAM
        message = await self._inbound.get()
        # A get woken just before disposal must not hand out a discarded message.
        return END_OF_STREAM if self.is_disposed else message

    async def __aiter__(self) -> AsyncIterator[bytes]:
        """Receive each message the client sends, until `get()` returns `END_OF_STREAM`.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
        """
        while (message := await self.get()) is not END_OF_STREAM:
            yield message

    async def close(self) -> None:
        """End the server to client direction.

        The peer still drains what is buffered. A no-op once the direction is closed or
        the channel is disposed.

        Raises:
            ChannelDirectionError: If the channel carries no server to client direction.
        """
        if self._outbound is None:
            raise ChannelDirectionError(
                channel_id=self.channel_id,
                operation="close",
                direction=self.spec.direction,
            )
        if self.is_disposed or self._outbound_closed:
            return
        self._outbound_closed = True
        await self._outbound.shutdown(immediate=False)

    # The methods below are server internals: the channels service attaches and
    # disposes, the owner of a capability's channels releases the receiver.

    def _attach(self) -> ChannelPeer:
        self._peer = ChannelPeer(channel=self)
        return self._peer

    # Synchronous so it can run from done callbacks and teardown that cannot await.
    # Waking buffer waiters needs the buffers' locks, so that half is `_discard_buffers`,
    # which the caller schedules.
    def _mark_disposed(self) -> None:
        self._disposed.set()

    async def _discard_buffers(self) -> None:
        for buffer in (self._outbound, self._inbound):
            if buffer is not None:
                await buffer.shutdown(immediate=True)

    async def _release_receiver(self) -> None:
        if self._inbound is None or self._receiver_gone.is_set():
            return
        self._receiver_gone.set()
        await self._inbound.shutdown(immediate=True)


class ChannelPeer:
    """The client-side end of an open channel, held by whatever serves the attached
    client.

    Returned by the channels service when a peer attaches. It mirrors the server-side
    end: it receives what the server sends and sends what the server receives. Once
    detached, every operation raises `ChannelPeerDetachedError`.
    """

    def __init__(self, channel: OpenChannel):
        """Create the peer of a channel. Peers are created by attaching through the
        channels service.

        Args:
            channel: The channel this is the peer of.
        """
        self._channel = channel
        self._detached = False
        # What the client was told it may send and has not sent yet.
        self._credit = 0

    @property
    def channel(self) -> OpenChannel:
        """The channel this is the peer of."""
        return self._channel

    async def wait_readable(self) -> int:
        """Wait until a message from the server is available or the server to client
        direction has ended, without taking anything.

        On a `LATEST` channel the message may be replaced by a larger one while the caller
        waits for something else, so ask again before taking it.

        Returns:
            The credit the next message uses, or 0 once the direction has ended.

        Raises:
            ChannelDirectionError: If the channel carries no server to client direction.
            ChannelPeerDetachedError: If this peer has detached.
        """
        outbound = self._require_outbound(operation="wait for a message")
        return await outbound.wait_readable()

    async def receive(self) -> bytes | END_OF_STREAM:
        """Take the next message the server sent.

        Blocks until a message is available.

        Returns:
            The next message, or `END_OF_STREAM` once the server to client direction is
            drained or the channel is disposed.

        Raises:
            ChannelDirectionError: If the channel carries no server to client direction.
            ChannelPeerDetachedError: If this peer has detached.
        """
        outbound = self._require_outbound(operation="receive")
        if self._channel.is_disposed:
            return END_OF_STREAM
        message = await outbound.get()
        # A receive woken just before disposal must not hand out a discarded message.
        return END_OF_STREAM if self._channel.is_disposed else message

    async def wait_credit(self) -> int:
        """Wait until the client may send more, or the client to server direction has
        ended.

        Credit stands for free space in the inbound buffer. It adds up over calls, and
        each message sent uses some. Together it never exceeds the free space, so a
        message within it can always be sent at once.

        Returns:
            How many more bytes the client may send, or 0 once the direction has ended.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
            ChannelPeerDetachedError: If this peer has detached.
        """
        inbound = self._require_inbound(operation="wait for credit")
        credit = await inbound.wait_space(reserved=lambda: self._credit)
        self._credit += credit
        return credit

    async def send(self, message: bytes) -> None:
        """Deliver one client message to the server.

        The message uses credit, which `wait_credit` returns.

        Args:
            message: The message.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
            ChannelReceiverGoneError: If nothing on the server reads the direction any
                more or the channel is disposed.
            ChannelClosedError: If the client already closed the direction.
            ChannelCreditExceededError: If the message needs more credit than is left.
            ChannelPeerDetachedError: If this peer has detached.
        """
        channel = self._channel
        inbound = self._require_inbound(operation="send")
        if channel.is_disposed or channel._receiver_gone.is_set():
            raise ChannelReceiverGoneError(channel_id=channel.channel_id)
        if channel._inbound_closed:
            raise ChannelClosedError(channel_id=channel.channel_id)
        cost = channel_message_cost(message)
        if cost > self._credit:
            raise ChannelCreditExceededError(
                channel_id=channel.channel_id, message_cost=cost, credit=self._credit
            )
        try:
            await inbound.put(entry=message)
            # Nothing else runs between the message landing in the buffer and this, so
            # `wait_credit` never counts its space twice or not at all.
            self._credit -= cost
        except asyncio.QueueShutDown:
            if channel.is_disposed or channel._receiver_gone.is_set():
                raise ChannelReceiverGoneError(channel_id=channel.channel_id) from None
            raise ChannelClosedError(channel_id=channel.channel_id) from None
        # Disposal marks the channel before its buffers are shut down, so a send woken
        # in between lands in a buffer about to be discarded.
        if channel.is_disposed:
            raise ChannelReceiverGoneError(channel_id=channel.channel_id)

    async def close_inbound(self) -> None:
        """End the client to server direction.

        The server still drains what is buffered. A no-op once the direction is closed,
        its receiver is gone or the channel is disposed.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
            ChannelPeerDetachedError: If this peer has detached.
        """
        channel = self._channel
        inbound = self._require_inbound(operation="close the inbound direction")
        if (
            channel.is_disposed
            or channel._receiver_gone.is_set()
            or channel._inbound_closed
        ):
            return
        channel._inbound_closed = True
        await inbound.shutdown(immediate=False)

    async def wait_disposed(self) -> None:
        """Wait until the channel is disposed.

        Raises:
            ChannelPeerDetachedError: If this peer has detached.
        """
        self._require_attached(operation="wait for disposal")
        await self._channel._disposed.wait()

    async def wait_receiver_gone(self) -> None:
        """Wait until nothing on the server reads the client to server direction any
        more. Disposal alone does not end the wait: use `wait_disposed` for that.

        Raises:
            ChannelDirectionError: If the channel carries no client to server direction.
            ChannelPeerDetachedError: If this peer has detached.
        """
        self._require_inbound(operation="wait for the receiver to go")
        await self._channel._receiver_gone.wait()

    # Called by the channels service. An operation already waiting is not interrupted, and
    # completes as this peer's.
    def _detach(self) -> None:
        if self._detached:
            return
        self._detached = True
        if self._channel._peer is self:
            self._channel._peer = None

    def _require_attached(self, operation: str) -> None:
        if self._detached:
            raise ChannelPeerDetachedError(
                channel_id=self._channel.channel_id, operation=operation
            )

    def _require_outbound(self, operation: str) -> ChannelBuffer:
        self._require_attached(operation=operation)
        if self._channel._outbound is None:
            raise ChannelDirectionError(
                channel_id=self._channel.channel_id,
                operation=operation,
                direction=self._channel.spec.direction,
            )
        return self._channel._outbound

    def _require_inbound(self, operation: str) -> ChannelBuffer:
        self._require_attached(operation=operation)
        if self._channel._inbound is None:
            raise ChannelDirectionError(
                channel_id=self._channel.channel_id,
                operation=operation,
                direction=self._channel.spec.direction,
            )
        return self._channel._inbound
