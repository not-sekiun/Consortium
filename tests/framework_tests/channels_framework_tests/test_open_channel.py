import asyncio

import pytest

from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDelivery,
    ChannelDirection,
    ChannelInboundState,
    ChannelOutboundState,
    ChannelPeer,
    ChannelSpec,
    OpenChannel,
)
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelClosedError,
    ChannelCreditExceededError,
    ChannelDirectionError,
    ChannelMessageTooLargeError,
    ChannelPeerDetachedError,
)

pytestmark = pytest.mark.anyio

# Registration, attachment and disposal belong to the channels service and are covered by
# its tests. These exercise the two ends of a channel: the server end (`OpenChannel`) and
# the client end (`ChannelPeer`), which the websocket handler drives.


async def _open(
    direction: ChannelDirection,
    capacity: int = 1024,
    delivery: ChannelDelivery = ChannelDelivery.RELIABLE,
) -> tuple[OpenChannel, ChannelPeer]:
    channel = OpenChannel(
        spec=ChannelSpec(
            name="test", direction=direction, capacity=capacity, delivery=delivery
        ),
        data={},
    )
    peer = ChannelPeer(channel=channel)
    if direction.has_inbound:
        assert await peer.wait_credit() == capacity
    return channel, peer


async def _assert_blocks(awaitable) -> asyncio.Task:
    task = asyncio.ensure_future(awaitable)
    await asyncio.sleep(0.01)
    assert not task.done()
    return task


async def test_messages_reach_the_peer_whole_and_in_order():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)

    await channel.put(b"first")
    await channel.put(b"second")

    assert await peer.receive() == b"first"
    assert await peer.receive() == b"second"


async def test_client_messages_reach_the_server_whole_and_in_order():
    channel, peer = await _open(direction=ChannelDirection.INPUT)

    await peer.send(b"first")
    await peer.send(b"second")

    assert await channel.get() == b"first"
    assert await channel.get() == b"second"


async def test_iterating_receives_every_message_until_the_client_ends_its_direction():
    channel, peer = await _open(direction=ChannelDirection.INPUT)
    await peer.send(b"first")
    await peer.send(b"")
    await peer.close_inbound()

    assert [message async for message in channel] == [b"first", b""]


async def test_a_bytearray_is_copied_rather_than_buffered_by_reference():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)
    message = bytearray(b"original")

    await channel.put(message)
    message[:] = b"mutated!"

    assert await peer.receive() == b"original"


async def test_capacity_counts_message_bytes():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT, capacity=8)

    await asyncio.wait_for(channel.put(b"12345678"), timeout=1)
    assert channel.outbound_buffered_bytes == 8
    parked = await _assert_blocks(channel.put(b"9"))

    assert await peer.receive() == b"12345678"
    await asyncio.wait_for(parked, timeout=1)
    assert channel.outbound_buffered_bytes == 1


async def test_an_empty_message_is_valid_but_costs_one_byte():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT, capacity=1)

    await channel.put(b"")
    parked = await _assert_blocks(channel.put(b""))

    assert await peer.receive() == b""
    await asyncio.wait_for(parked, timeout=1)
    assert await peer.receive() == b""


async def test_a_message_larger_than_the_capacity_is_rejected_even_when_empty():
    channel, peer = await _open(direction=ChannelDirection.BIDIRECTIONAL, capacity=4)

    with pytest.raises(ChannelMessageTooLargeError):
        await channel.put(b"12345")
    with pytest.raises(ChannelCreditExceededError):
        await peer.send(b"12345")

    assert channel.outbound_buffered_bytes == 0
    assert channel.inbound_buffered_bytes == 0


@pytest.mark.parametrize(
    ("direction", "operation"),
    [
        (ChannelDirection.INPUT, lambda channel, peer: channel.put(b"x")),
        (ChannelDirection.INPUT, lambda channel, peer: channel.close()),
        (ChannelDirection.INPUT, lambda channel, peer: peer.receive()),
        (ChannelDirection.INPUT, lambda channel, peer: peer.wait_readable()),
        (ChannelDirection.OUTPUT, lambda channel, peer: channel.get()),
        (ChannelDirection.OUTPUT, lambda channel, peer: peer.send(b"x")),
        (ChannelDirection.OUTPUT, lambda channel, peer: peer.close_inbound()),
        (ChannelDirection.OUTPUT, lambda channel, peer: peer.wait_credit()),
        (ChannelDirection.OUTPUT, lambda channel, peer: peer.wait_receiver_gone()),
    ],
)
async def test_an_operation_on_a_direction_the_channel_lacks_is_rejected(
    direction, operation
):
    channel, peer = await _open(direction=direction)

    with pytest.raises(ChannelDirectionError):
        await operation(channel, peer)


async def test_states_are_reported_only_for_the_directions_a_channel_carries():
    output, _ = await _open(direction=ChannelDirection.OUTPUT)
    input_, _ = await _open(direction=ChannelDirection.INPUT)

    assert output.outbound_state is ChannelOutboundState.OPEN
    assert output.inbound_state is None
    assert output.inbound_buffered_bytes is None
    assert input_.inbound_state is ChannelInboundState.OPEN
    assert input_.outbound_state is None
    assert input_.outbound_buffered_bytes is None


async def test_closing_lets_the_peer_drain_then_ends_the_stream():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)
    await channel.put(b"last words")

    await channel.close()

    assert channel.outbound_state is ChannelOutboundState.CLOSED
    assert channel.has_work_left
    assert await peer.receive() == b"last words"
    assert channel.outbound_state is ChannelOutboundState.DRAINED
    assert not channel.has_work_left
    assert await peer.receive() is END_OF_STREAM


async def test_closing_wakes_a_peer_waiting_for_a_message():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)
    waiting = await _assert_blocks(peer.receive())

    await channel.close()

    assert await asyncio.wait_for(waiting, timeout=1) is END_OF_STREAM


async def test_nothing_may_be_put_after_closing_and_closing_again_is_a_no_op():
    channel, _ = await _open(direction=ChannelDirection.OUTPUT)
    await channel.close()

    with pytest.raises(ChannelClosedError):
        await channel.put(b"too late")
    await channel.close()

    assert channel.outbound_state is ChannelOutboundState.DRAINED


async def test_the_client_closing_inbound_lets_the_server_drain_then_ends_the_stream():
    channel, peer = await _open(direction=ChannelDirection.INPUT)
    await peer.send(b"last words")

    await peer.close_inbound()

    assert channel.inbound_state is ChannelInboundState.CLOSED
    assert not channel.has_work_left
    with pytest.raises(ChannelClosedError):
        await peer.send(b"too late")
    assert await channel.get() == b"last words"
    assert await channel.get() is END_OF_STREAM


async def test_a_bidirectional_channel_ends_each_direction_independently():
    channel, peer = await _open(direction=ChannelDirection.BIDIRECTIONAL)

    await channel.close()

    assert channel.outbound_state is ChannelOutboundState.DRAINED
    assert channel.inbound_state is ChannelInboundState.OPEN
    assert channel.has_work_left
    await peer.send(b"still open")
    assert await channel.get() == b"still open"


async def test_waiting_until_readable_takes_nothing():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)
    waiting = await _assert_blocks(peer.wait_readable())

    await channel.put(b"message")

    assert await asyncio.wait_for(waiting, timeout=1) == len(b"message")
    assert channel.outbound_buffered_bytes == len(b"message")
    assert await peer.receive() == b"message"


async def test_waiting_until_readable_returns_once_the_direction_ends():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)
    waiting = await _assert_blocks(peer.wait_readable())

    await channel.close()

    assert await asyncio.wait_for(waiting, timeout=1) == 0


async def test_a_peer_gets_credit_back_as_the_server_reads():
    channel, peer = await _open(direction=ChannelDirection.INPUT, capacity=8)
    for message in (b"1", b"", b"345678"):
        await peer.send(message)
    waiting = await _assert_blocks(peer.wait_credit())
    with pytest.raises(ChannelCreditExceededError):
        await peer.send(b"9")

    # Not for one byte: less than a quarter of the capacity is not worth telling.
    assert await channel.get() == b"1"
    await asyncio.sleep(0.01)
    assert not waiting.done()
    assert await channel.get() == b""

    assert await asyncio.wait_for(waiting, timeout=1) == 2
    await peer.send(b"90")
    assert [await channel.get(), await channel.get()] == [b"345678", b"90"]


# However little of its credit the client has used, a message as large as the capacity can
# be sent once everything was read.
async def test_an_empty_buffer_gives_all_credit_back():
    channel, peer = await _open(direction=ChannelDirection.INPUT, capacity=1024)
    await peer.send(b"x")
    waiting = await _assert_blocks(peer.wait_credit())

    assert await channel.get() == b"x"

    assert await asyncio.wait_for(waiting, timeout=1) == 1
    await peer.send(b"x" * 1024)


async def test_the_next_peer_gets_credit_for_the_space_that_is_left():
    channel, peer = await _open(direction=ChannelDirection.INPUT, capacity=1024)
    await peer.send(b"x" * 100)

    assert await ChannelPeer(channel=channel).wait_credit() == 924


async def test_waiting_for_credit_returns_once_the_direction_ends():
    channel, peer = await _open(direction=ChannelDirection.INPUT)
    waiting = await _assert_blocks(peer.wait_credit())

    await peer.close_inbound()

    assert await asyncio.wait_for(waiting, timeout=1) == 0


@pytest.mark.parametrize(
    "operation",
    [
        lambda peer: peer.receive(),
        lambda peer: peer.wait_readable(),
        lambda peer: peer.send(b"x"),
        lambda peer: peer.wait_credit(),
        lambda peer: peer.close_inbound(),
        lambda peer: peer.wait_disposed(),
        lambda peer: peer.wait_receiver_gone(),
    ],
    ids=[
        "receive",
        "wait_readable",
        "send",
        "wait_credit",
        "close_inbound",
        "wait_disposed",
        "wait_receiver_gone",
    ],
)
async def test_a_detached_peer_can_no_longer_use_the_channel(operation):
    channel, peer = await _open(direction=ChannelDirection.BIDIRECTIONAL)
    await channel.put(b"for the next peer")
    peer._detach()

    with pytest.raises(ChannelPeerDetachedError):
        await operation(peer)

    assert channel.outbound_buffered_bytes == len(b"for the next peer")
    assert channel.inbound_buffered_bytes == 0
    assert channel.inbound_state is ChannelInboundState.OPEN


async def test_a_latest_channel_replaces_what_was_not_read_and_never_blocks():
    channel, peer = await _open(
        direction=ChannelDirection.OUTPUT, capacity=8, delivery=ChannelDelivery.LATEST
    )

    async with asyncio.timeout(1):
        assert await channel.put(b"first") is False
        assert await channel.put(b"second") is True
        assert await channel.put(b"3") is True
    assert channel.outbound_buffered_bytes == 1
    assert await peer.wait_readable() == 1
    assert await peer.receive() == b"3"

    assert await channel.put(b"fourth") is False
    assert await peer.receive() == b"fourth"
    with pytest.raises(ChannelMessageTooLargeError):
        await channel.put(b"too large")


async def test_a_reader_waiting_on_a_latest_channel_gets_the_next_message():
    channel, peer = await _open(
        direction=ChannelDirection.OUTPUT, delivery=ChannelDelivery.LATEST
    )
    receiving = await _assert_blocks(peer.receive())

    await channel.put(b"message")

    assert await receiving == b"message"


async def test_a_closed_latest_channel_still_delivers_its_last_message():
    channel, peer = await _open(
        direction=ChannelDirection.OUTPUT, delivery=ChannelDelivery.LATEST
    )
    await channel.put(b"old")
    await channel.put(b"last")
    await channel.close()

    with pytest.raises(ChannelClosedError):
        await channel.put(b"after")
    assert channel.outbound_state is ChannelOutboundState.CLOSED
    assert await peer.receive() == b"last"
    assert await peer.receive() is END_OF_STREAM


async def test_a_reliable_channel_never_replaces_a_message():
    channel, peer = await _open(direction=ChannelDirection.OUTPUT)

    assert await channel.put(b"first") is False
    assert await channel.put(b"second") is False

    assert await peer.receive() == b"first"
