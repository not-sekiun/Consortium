import asyncio
import uuid

import pytest

from consortium.api.models.enums import EventType
from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDirection,
    ChannelSpec,
)
from consortium.framework.framework_exceptions.channels_framework_exceptions import (
    ChannelClosedError,
    ChannelReceiverGoneError,
)
from consortium.framework.service_exceptions.channels_service_exceptions import (
    ChannelAlreadyAttachedError,
    ChannelNotFoundError,
)
from consortium.server.services.channels_service import ChannelsService
from tests.services_tests.conftest import (
    RecordingEventsService,
    flush_background_tasks,
)

pytestmark = pytest.mark.anyio


def _spec(direction: ChannelDirection = ChannelDirection.BIDIRECTIONAL, capacity=1024):
    return ChannelSpec(name="test", direction=direction, capacity=capacity)


@pytest.fixture
def events_service() -> RecordingEventsService:
    return RecordingEventsService()


@pytest.fixture
def channels_service(events_service) -> ChannelsService:
    return ChannelsService(events_service=events_service)


async def test_an_opened_channel_is_registered_with_its_spec_and_data(channels_service):
    spec = _spec()

    channel = channels_service.open(spec=spec, data={"purpose": "diagnostics"})

    assert channel.spec is spec
    assert channel.data == {"purpose": "diagnostics"}
    assert channels_service.get(channel_id=channel.channel_id) is channel
    assert channels_service.get(channel_id=str(channel.channel_id).upper()) is (channel)
    assert channels_service.get_all() == [channel]


async def test_every_opened_channel_gets_its_own_id(channels_service):
    spec = _spec()

    first = channels_service.open(spec=spec, data={})
    second = channels_service.open(spec=spec, data={})

    assert first.channel_id != second.channel_id
    assert channels_service.get_all() == [first, second]


@pytest.mark.parametrize(
    "operation",
    ["get", "attach", "dispose"],
)
@pytest.mark.parametrize("channel_id", [uuid.uuid4(), "not-a-uuid"])
async def test_an_unregistered_id_is_not_found(channels_service, operation, channel_id):
    channels_service.open(spec=_spec(), data={})

    with pytest.raises(ChannelNotFoundError):
        getattr(channels_service, operation)(channel_id=channel_id)

    assert len(channels_service.get_all()) == 1


async def test_an_attached_peer_is_the_client_end_of_the_channel(channels_service):
    channel = channels_service.open(spec=_spec(), data={})

    peer = channels_service.attach(channel_id=channel.channel_id)

    assert channel.is_attached
    assert peer.channel is channel
    await channel.put(b"to the client")
    await peer.wait_credit()
    await peer.send(b"to the server")
    assert await peer.receive() == b"to the client"
    assert await channel.get() == b"to the server"


async def test_a_second_attach_is_rejected_without_touching_the_first(channels_service):
    channel = channels_service.open(spec=_spec(), data={})
    peer = channels_service.attach(channel_id=channel.channel_id)

    with pytest.raises(ChannelAlreadyAttachedError):
        channels_service.attach(channel_id=channel.channel_id)

    assert channel.is_attached
    await channel.put(b"still delivered")
    assert await peer.receive() == b"still delivered"


async def test_detaching_lets_another_peer_attach(channels_service):
    channel = channels_service.open(spec=_spec(), data={})
    first = channels_service.attach(channel_id=channel.channel_id)

    channels_service.detach(peer=first)
    channels_service.detach(peer=first)

    assert not channel.is_attached
    second = channels_service.attach(channel_id=channel.channel_id)
    # A stale peer detaching again must not release the new attachment.
    channels_service.detach(peer=first)
    assert channel.is_attached
    channels_service.detach(peer=second)
    assert not channel.is_attached


async def test_a_channel_read_to_its_end_is_disposed_when_its_peer_detaches(
    channels_service,
):
    channel = channels_service.open(
        spec=_spec(direction=ChannelDirection.OUTPUT), data={}
    )
    await channel.put(b"first")
    await channel.put(b"last")
    await channel.close()
    peer = channels_service.attach(channel_id=channel.channel_id)
    assert await peer.receive() == b"first"
    channels_service.detach(peer=peer)
    # Something is left to read.
    assert channels_service.get_all() == [channel]

    peer = channels_service.attach(channel_id=channel.channel_id)
    assert await peer.receive() == b"last"
    assert await peer.receive() is END_OF_STREAM
    assert not channel.is_disposed
    channels_service.detach(peer=peer)

    assert channel.is_disposed
    assert channels_service.get_all() == []
    channels_service.detach(peer=peer)


# The code that opened the channel may still use it, whatever the client did.
@pytest.mark.parametrize("direction", list(ChannelDirection))
async def test_a_channel_the_server_still_uses_outlives_its_peer(
    channels_service, direction
):
    channel = channels_service.open(spec=_spec(direction=direction), data={})
    peer = channels_service.attach(channel_id=channel.channel_id)
    if direction.has_inbound:
        await peer.close_inbound()
    if direction is ChannelDirection.BIDIRECTIONAL:
        await channel.close()

    channels_service.detach(peer=peer)

    assert channels_service.get_all() == [channel]


async def test_dispose_unregisters_the_channel_and_marks_it_disposed_at_once(
    channels_service,
):
    channel = channels_service.open(spec=_spec(), data={})

    channels_service.dispose(channel_id=channel.channel_id)

    assert channel.is_disposed
    assert channels_service.get_all() == []
    with pytest.raises(ChannelNotFoundError):
        channels_service.get(channel_id=channel.channel_id)
    with pytest.raises(ChannelNotFoundError):
        channels_service.dispose(channel_id=channel.channel_id)


async def test_opening_and_disposing_emit_events_carrying_the_channel(
    channels_service, events_service
):
    channel = channels_service.open(spec=_spec(), data={"purpose": "diagnostics"})
    await flush_background_tasks()
    [opened] = events_service.events_of_type(EventType.CHANNEL_OPENED)
    assert opened.data["channel_id"] == str(channel.channel_id)
    assert opened.data["data"] == {"purpose": "diagnostics"}
    assert events_service.events_of_type(EventType.CHANNEL_DISPOSED) == []

    channels_service.dispose(channel_id=channel.channel_id)
    await flush_background_tasks()

    [disposed] = events_service.events_of_type(EventType.CHANNEL_DISPOSED)
    assert disposed.data["channel_id"] == str(channel.channel_id)


async def test_dispose_wakes_the_attached_peer(channels_service):
    channel = channels_service.open(spec=_spec(), data={})
    peer = channels_service.attach(channel_id=channel.channel_id)
    waiting = asyncio.ensure_future(peer.wait_disposed())
    await asyncio.sleep(0)

    channels_service.dispose(channel_id=channel.channel_id)

    await asyncio.wait_for(waiting, timeout=1)
    with pytest.raises(ChannelReceiverGoneError):
        await peer.send(b"too late")


async def test_dispose_discards_buffered_messages_in_both_directions(channels_service):
    channel = channels_service.open(spec=_spec(), data={})
    peer = channels_service.attach(channel_id=channel.channel_id)
    await channel.put(b"never delivered")
    await peer.wait_credit()
    await peer.send(b"never received")

    channels_service.dispose(channel_id=channel.channel_id)
    await flush_background_tasks()

    assert await peer.receive() is END_OF_STREAM
    assert await channel.get() is END_OF_STREAM
    assert channel.outbound_buffered_bytes == 0
    assert channel.inbound_buffered_bytes == 0


async def test_dispose_wakes_server_side_waiters(channels_service):
    channel = channels_service.open(spec=_spec(capacity=1), data={})
    await channel.put(b"x")
    blocked_put = asyncio.ensure_future(channel.put(b"y"))
    blocked_get = asyncio.ensure_future(channel.get())
    await asyncio.sleep(0)

    channels_service.dispose(channel_id=channel.channel_id)

    with pytest.raises(ChannelClosedError):
        await asyncio.wait_for(blocked_put, timeout=1)
    assert await asyncio.wait_for(blocked_get, timeout=1) is END_OF_STREAM


async def test_waiters_woken_just_before_disposal_still_see_it(channels_service):
    channel = channels_service.open(spec=_spec(capacity=1), data={})
    peer = channels_service.attach(channel_id=channel.channel_id)
    await peer.wait_credit()
    await channel.put(b"x")
    blocked_put = asyncio.ensure_future(channel.put(b"y"))
    blocked_get = asyncio.ensure_future(channel.get())
    await asyncio.sleep(0)

    # Each frees or fills a buffer and wakes its waiter, which has not resumed yet when
    # the channel is disposed: none of these calls yields to the event loop.
    await peer.send(b"z")
    assert await peer.receive() == b"x"
    channels_service.dispose(channel_id=channel.channel_id)

    assert await asyncio.wait_for(blocked_get, timeout=1) is END_OF_STREAM
    with pytest.raises(ChannelClosedError):
        await asyncio.wait_for(blocked_put, timeout=1)


async def test_disposal_dominates_close_and_put(channels_service):
    channel = channels_service.open(spec=_spec(), data={})
    channels_service.dispose(channel_id=channel.channel_id)

    await channel.close()

    assert not channel.has_work_left
    with pytest.raises(ChannelClosedError):
        await channel.put(b"too late")


async def test_channel_list_is_filtered_by_id_and_paged_in_the_order_of_opening(
    channels_service,
):
    first, second = (channels_service.open(spec=_spec(), data={}) for _ in range(2))

    for filters, expected in (
        ({}, [first, second]),
        ({"ids": [second.channel_id, first.channel_id]}, [first, second]),
        ({"id_prefix": str(second.channel_id)}, [second]),
        # A channel has no text to search.
        ({"search": "test"}, []),
        ({"limit": 1, "offset": 1}, [second]),
    ):
        assert channels_service.get_all(**filters) == expected, filters
