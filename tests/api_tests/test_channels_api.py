"""E2E tests for the channels routes (/api/ws/channels) and the channel websocket."""

import asyncio
import uuid

import pytest

from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.enums import UserPermissions
from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDirection,
    ChannelInboundState,
    ChannelSpec,
    OpenChannel,
)
from consortium.server.server_services import ServerServices
from tests.api_tests.utils import validate_response
from tests.api_tests.websocket_helpers import open_with_ticket

pytestmark = pytest.mark.anyio

_CHANNELS_PATH = "/api/ws/channels"


@pytest.fixture
async def open_channel(services: ServerServices):
    """Factory opening channels on the live server, disposed again after the test."""
    opened: list[OpenChannel] = []

    def _open(direction: ChannelDirection, capacity: int = 1024) -> OpenChannel:
        channel = services.channels_service.open(
            spec=ChannelSpec(name="test", direction=direction, capacity=capacity),
            data={"opened_by": "test"},
        )
        opened.append(channel)
        return channel

    yield _open

    for channel in opened:
        if services.channels_service.find_channel(channel_id=channel.channel_id):
            services.channels_service.dispose(channel_id=channel.channel_id)


@pytest.fixture
def attach(ws_factory, admin_client):
    """Attach a websocket to a channel as the admin, returning it once accepted."""

    async def _attach(channel_id, client=admin_client):
        ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel_id}")
        assert await open_with_ticket(ws, client)
        return ws

    return _attach


@pytest.fixture
async def spectator_with_channels_permission(spectator_client, services):
    """Grants the spectator's role USE_CHANNELS_WEBSOCKET for the test's duration and
    yields the role ID, so a test can revoke it again mid-connection."""
    role_id = (await spectator_client.get("/api/users/me")).json()["role"]["role_id"]
    authorization_service = services.authorization_service
    role = await authorization_service.get_role_by_role_id(role_id=role_id)
    await authorization_service.update_role_by_role_id(
        role_id=role_id,
        permissions=[*role.permissions, UserPermissions.USE_CHANNELS_WEBSOCKET],
    )

    yield role_id

    await authorization_service.update_role_by_role_id(
        role_id=role_id, permissions=role.permissions
    )


async def _revoke_channels_permission(services: ServerServices, role_id) -> None:
    authorization_service = services.authorization_service
    role = await authorization_service.get_role_by_role_id(role_id=role_id)
    await authorization_service.update_role_by_role_id(
        role_id=role_id,
        permissions=[
            permission
            for permission in role.permissions
            if permission != UserPermissions.USE_CHANNELS_WEBSOCKET
        ],
    )


async def _attach_as_spectator(ws_factory, spectator_client, channel_id):
    ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel_id}")
    assert await open_with_ticket(ws, spectator_client)
    return ws


async def _wait_until(predicate) -> None:
    async with asyncio.timeout(2):
        while not predicate():
            await asyncio.sleep(0.01)


# ---------------------------------------------------------------------------
# Metadata routes
# ---------------------------------------------------------------------------


async def test_open_channels_are_listed_and_fetched_with_their_metadata(
    admin_client, open_channel
):
    output = open_channel(direction=ChannelDirection.OUTPUT)
    await output.put(b"buffered")

    listed = validate_response(
        test_response=await admin_client.get(_CHANNELS_PATH),
        expected_model=list[ChannelModel],
        expected_status_code=200,
    ).json()
    fetched = validate_response(
        test_response=await admin_client.get(f"{_CHANNELS_PATH}/{output.channel_id}"),
        expected_model=ChannelModel,
        expected_status_code=200,
    ).json()

    assert fetched in listed
    assert fetched == {
        "channel_id": str(output.channel_id),
        "direction": "OUTPUT",
        "content_type": "text/plain",
        "capacity": 1024,
        "delivery": "RELIABLE",
        "data": {"opened_by": "test"},
        "outbound_state": "OPEN",
        "inbound_state": None,
        "is_attached": False,
        "outbound_buffered_bytes": len(b"buffered"),
        "inbound_buffered_bytes": None,
    }


async def test_fetching_a_channel_that_is_not_open_is_a_404(admin_client):
    validate_response(
        test_response=await admin_client.get(f"{_CHANNELS_PATH}/{uuid.uuid4()}"),
        expected_error_code="CHANNEL_NOT_FOUND_ERROR",
        expected_status_code=404,
    )


async def test_the_channels_permission_gates_the_routes_and_the_handshake(
    spectator_client, ws_factory, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)

    for path in (_CHANNELS_PATH, f"{_CHANNELS_PATH}/{channel.channel_id}"):
        validate_response(
            test_response=await spectator_client.get(path),
            expected_error_code="FORBIDDEN_ERROR",
            expected_status_code=403,
        )
    # The spectator can still get a ticket (it holds the events permission), but the
    # handshake is refused before accept, which a real client sees as HTTP 403.
    ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel.channel_id}")
    assert not await open_with_ticket(ws, spectator_client)
    assert ws.close_code == 1008
    assert not channel.is_attached


# ---------------------------------------------------------------------------
# Attaching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("channel_id", [uuid.uuid4(), "not-a-uuid"])
async def test_attaching_to_a_channel_that_is_not_open_closes_with_4404(
    ws_factory, admin_client, channel_id
):
    ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel_id}")

    assert not await open_with_ticket(ws, admin_client)
    assert ws.close_code == 4404


async def test_a_second_peer_closes_with_4409_and_leaves_the_first_attached(
    attach, ws_factory, admin_client, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    first = await attach(channel.channel_id)
    second = ws_factory(path=f"{_CHANNELS_PATH}/{channel.channel_id}")

    assert not await open_with_ticket(second, admin_client)

    assert second.close_code == 4409
    assert channel.is_attached
    await channel.put(b"still delivered")
    assert await first.receive_bytes() == b"still delivered"


async def test_attaching_to_a_channel_with_nothing_left_closes_with_1000(
    ws_factory, admin_client, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    await channel.close()
    ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel.channel_id}")

    assert not await open_with_ticket(ws, admin_client)
    assert ws.close_code == 1000


async def test_the_attachment_is_released_when_the_socket_ends(attach, open_channel):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    ws = await attach(channel.channel_id)
    assert channel.is_attached

    await ws.disconnect(code=1001)

    assert not channel.is_attached
    await attach(channel.channel_id)


# ---------------------------------------------------------------------------
# Serving
# ---------------------------------------------------------------------------


async def test_server_messages_arrive_whole_then_close_with_1000_once_drained(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    await channel.put(b"before attaching")
    ws = await attach(channel.channel_id)

    await channel.put(b"")
    await channel.put(b"after attaching")
    await channel.close()

    assert await ws.receive_bytes() == b"before attaching"
    assert await ws.receive_bytes() == b""
    assert await ws.receive_bytes() == b"after attaching"
    assert await ws.wait_close_code() == 1000


async def test_client_messages_arrive_whole_and_a_client_1000_closes_inbound(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await attach(channel.channel_id)

    await ws.send_bytes(b"first")
    await ws.send_bytes(b"second")
    await ws.disconnect(code=1000)

    assert channel.inbound_state is ChannelInboundState.CLOSED
    assert await channel.get() == b"first"
    assert await channel.get() == b"second"
    assert await channel.get() is END_OF_STREAM


async def test_a_client_detaching_with_1001_leaves_inbound_open(attach, open_channel):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await attach(channel.channel_id)

    await ws.disconnect(code=1001)

    assert channel.inbound_state is ChannelInboundState.OPEN
    assert not channel.is_attached


async def test_a_bidirectional_channel_continues_inbound_after_outbound_drains(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id)
    await channel.close()
    assert await ws.wait_close_code() == 1000

    again = await attach(channel.channel_id)
    await again.send_bytes(b"still listening")

    assert await asyncio.wait_for(channel.get(), timeout=2) == b"still listening"


@pytest.mark.parametrize(
    ("direction", "send"),
    [
        (ChannelDirection.INPUT, lambda ws: ws.send_text("text is not a message")),
        (ChannelDirection.OUTPUT, lambda ws: ws.send_bytes(b"not a sender here")),
    ],
    ids=["text-message", "binary-on-output-only"],
)
async def test_unsupported_client_messages_close_with_1003(
    attach, open_channel, direction, send
):
    channel = open_channel(direction=direction)
    ws = await attach(channel.channel_id)

    await send(ws)

    assert await ws.wait_close_code() == 1003


async def test_a_client_message_larger_than_the_capacity_closes_with_1009(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT, capacity=4)
    ws = await attach(channel.channel_id)

    await ws.send_bytes(b"12345")

    assert await ws.wait_close_code() == 1009
    assert channel.inbound_buffered_bytes == 0


async def test_disposing_an_attached_channel_closes_with_4410(
    attach, open_channel, services
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id)

    services.channels_service.dispose(channel_id=channel.channel_id)

    assert await ws.wait_close_code() == 4410


async def test_a_client_only_sending_closes_with_4410_once_the_receiver_is_gone(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id)
    await channel.close()
    assert await ws.wait_close_code() == 1000
    again = await attach(channel.channel_id)
    # As in the test below: the receiver going is driven directly on a bare channel.
    await channel._release_receiver()

    assert await again.wait_close_code() == 4410


async def test_a_client_writing_after_the_receiver_is_gone_closes_with_4410(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id)
    # The public way a receiver goes is a capability finishing, which the capability
    # channel tests cover. Here the server end gives up its receiver directly so the
    # handler's response can be observed on a bare channel.
    await channel._release_receiver()

    await ws.send_bytes(b"nobody is listening")

    assert await ws.wait_close_code() == 4410


async def test_revoking_the_permission_closes_with_1008_at_the_next_message(
    ws_factory,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    ws = await _attach_as_spectator(ws_factory, spectator_client, channel.channel_id)
    await channel.put(b"delivered")
    assert await ws.receive_bytes() == b"delivered"

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )
    await channel.put(b"withheld")

    assert await ws.wait_close_code() == 1008
    # Checked before taking: the message stays for whoever attaches next.
    assert channel.outbound_buffered_bytes == len(b"withheld")


async def test_a_full_inbound_buffer_holds_the_client_until_the_server_reads(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT, capacity=4)
    ws = await attach(channel.channel_id)

    await ws.send_bytes(b"1234")
    await ws.send_bytes(b"5678")
    await _wait_until(lambda: channel.inbound_buffered_bytes == 4)
    await asyncio.sleep(0.05)
    assert channel.inbound_buffered_bytes == 4

    assert await channel.get() == b"1234"
    assert await asyncio.wait_for(channel.get(), timeout=2) == b"5678"


async def test_a_revocation_while_a_message_waits_for_space_withholds_it(
    ws_factory,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
):
    channel = open_channel(direction=ChannelDirection.INPUT, capacity=4)
    ws = await _attach_as_spectator(ws_factory, spectator_client, channel.channel_id)
    await ws.send_bytes(b"1234")
    await ws.send_bytes(b"5678")
    await _wait_until(lambda: channel.inbound_buffered_bytes == 4)

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )
    assert await channel.get() == b"1234"

    assert await ws.wait_close_code() == 1008
    assert channel.inbound_buffered_bytes == 0
    assert channel.inbound_state is ChannelInboundState.OPEN


async def test_a_revoked_client_closing_with_1000_only_detaches(
    ws_factory,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await _attach_as_spectator(ws_factory, spectator_client, channel.channel_id)

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )
    await ws.disconnect(code=1000)

    assert channel.inbound_state is ChannelInboundState.OPEN
    assert not channel.is_attached
