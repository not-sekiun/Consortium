"""E2E tests for the channels routes (/api/ws/channels) and the channel websocket."""

import asyncio
import json
import uuid

import pytest

from consortium.api.models.channel_models import ChannelModel
from consortium.api.models.enums import UserPermissions
from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDelivery,
    ChannelDirection,
    ChannelInboundState,
    ChannelSpec,
    OpenChannel,
)
from consortium.server.server_services import ServerServices
from consortium.server.services import channels_websocket_service
from tests.api_tests.utils import validate_response
from tests.api_tests.websocket_helpers import open_with_ticket

pytestmark = pytest.mark.anyio

_CHANNELS_PATH = "/api/ws/channels"


@pytest.fixture
async def open_channel(services: ServerServices):
    """Factory opening channels on the live server, disposed again after the test."""
    opened: list[OpenChannel] = []

    def _open(
        direction: ChannelDirection,
        capacity: int = 1024,
        delivery: ChannelDelivery = ChannelDelivery.RELIABLE,
    ) -> OpenChannel:
        channel = services.channels.open(
            spec=ChannelSpec(
                name="test", direction=direction, capacity=capacity, delivery=delivery
            ),
            data={"opened_by": "test"},
        )
        opened.append(channel)
        return channel

    yield _open

    for channel in opened:
        if services.channels.find(channel_id=channel.channel_id):
            services.channels.dispose(channel_id=channel.channel_id)


@pytest.fixture
def attach(ws_factory, admin_client):
    """Attach a websocket to a channel as the admin, returning it once accepted. With
    `credit`, the server may send that many bytes."""

    async def _attach(channel_id, client=admin_client, credit=0):
        ws = ws_factory(path=f"{_CHANNELS_PATH}/{channel_id}")
        assert await open_with_ticket(ws, client)
        if credit:
            await _grant(ws=ws, credit=credit)
        return ws

    return _attach


@pytest.fixture
async def spectator_with_channels_permission(spectator_client, services):
    """Grants the spectator's role USE_CHANNELS_WEBSOCKET for the test's duration and
    yields the role ID, so a test can revoke it again mid-connection."""
    role_id = (await spectator_client.get("/api/users/me")).json()["role"]["role_id"]
    authorization_service = services.authorization
    role = await authorization_service.get_role(role_id=role_id)
    await authorization_service.update_role(
        role_id=role_id,
        permissions=[*role.permissions, UserPermissions.USE_CHANNELS_WEBSOCKET],
    )

    yield role_id

    await authorization_service.update_role(
        role_id=role_id, permissions=role.permissions
    )


async def _grant(ws, credit: int) -> None:
    await ws.send_json({"type": "credit", "bytes": credit})


async def _revoke_channels_permission(services: ServerServices, role_id) -> None:
    authorization_service = services.authorization
    role = await authorization_service.get_role(role_id=role_id)
    await authorization_service.update_role(
        role_id=role_id,
        permissions=[
            permission
            for permission in role.permissions
            if permission != UserPermissions.USE_CHANNELS_WEBSOCKET
        ],
    )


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
        "content_type": "TEXT",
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
    attach, channel_id
):
    ws = await attach(channel_id)

    assert await ws.wait_close_code() == 4404


async def test_a_second_peer_closes_with_4409_and_leaves_the_first_attached(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    first = await attach(channel.channel_id, credit=1024)

    second = await attach(channel.channel_id)

    assert await second.wait_close_code() == 4409
    assert channel.is_attached
    await channel.put(b"still delivered")
    assert await first.receive_frame() == b"still delivered"


async def test_attaching_to_a_channel_with_nothing_left_closes_with_1000(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    await channel.close()

    ws = await attach(channel.channel_id)

    assert await ws.wait_close_code() == 1000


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
    ws = await attach(channel.channel_id, credit=1024)

    await channel.put(b"")
    await channel.put(b"after attaching")
    await channel.close()

    assert await ws.receive_frame() == b"before attaching"
    assert await ws.receive_frame() == b""
    assert await ws.receive_frame() == b"after attaching"
    assert await ws.wait_close_code() == 1000
    # Everything was read, so nothing is left to attach to.
    again = await attach(channel.channel_id)
    assert await again.wait_close_code() == 4404


async def test_client_messages_arrive_whole_until_the_client_ends_its_input(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await attach(channel.channel_id)
    await ws.receive_frame()

    await ws.send_bytes(b"first")
    await ws.send_bytes(b"second")
    await ws.send_json({"type": "end"})

    # Nothing is left to do on an INPUT channel.
    assert await ws.wait_close_code() == 1000
    assert channel.inbound_state is ChannelInboundState.CLOSED
    assert await channel.get() == b"first"
    assert await channel.get() == b"second"
    assert await channel.get() is END_OF_STREAM


async def test_ending_the_input_leaves_the_output_running(attach, open_channel):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id, credit=1024)
    await ws.receive_frame()

    await ws.send_json({"type": "end"})
    assert await asyncio.wait_for(channel.get(), timeout=2) is END_OF_STREAM
    await channel.put(b"the answer")
    await channel.close()

    assert await ws.receive_frame() == b"the answer"
    assert await ws.wait_close_code() == 1000


@pytest.mark.parametrize("code", [1000, 1001])
async def test_a_client_closing_its_socket_leaves_inbound_open(
    attach, open_channel, code
):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await attach(channel.channel_id)

    await ws.disconnect(code=code)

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
    await again.receive_frame()
    await again.send_bytes(b"still listening")

    assert await asyncio.wait_for(channel.get(), timeout=2) == b"still listening"


@pytest.mark.parametrize(
    ("direction", "send"),
    [
        (ChannelDirection.INPUT, lambda ws: ws.send_text("not a control message")),
        (ChannelDirection.OUTPUT, lambda ws: _grant(ws=ws, credit=0)),
        (ChannelDirection.INPUT, lambda ws: _grant(ws=ws, credit=1)),
        (ChannelDirection.OUTPUT, lambda ws: ws.send_json({"type": "end"})),
        (ChannelDirection.OUTPUT, lambda ws: ws.send_bytes(b"not a sender here")),
    ],
    ids=[
        "invalid-control-message",
        "no-credit",
        "credit-on-input-only",
        "end-on-output-only",
        "binary-on-output-only",
    ],
)
async def test_unsupported_client_messages_close_with_1003(
    attach, open_channel, direction, send
):
    channel = open_channel(direction=direction)
    ws = await attach(channel.channel_id)

    await send(ws)

    assert await ws.wait_close_code() == 1003


async def test_a_client_is_told_what_it_may_send_and_closed_with_1009_beyond_it(
    attach, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT, capacity=4)
    ws = await attach(channel.channel_id)

    assert json.loads(await ws.receive_frame()) == {"type": "credit", "bytes": 4}
    await ws.send_bytes(b"1234")
    assert await asyncio.wait_for(channel.get(), timeout=2) == b"1234"
    assert json.loads(await ws.receive_frame()) == {"type": "credit", "bytes": 4}
    await ws.send_bytes(b"567")
    await ws.send_bytes(b"89")

    assert await ws.wait_close_code() == 1009
    # What was within the credit is still delivered.
    assert channel.inbound_buffered_bytes == len(b"567")


async def test_the_server_sends_no_more_than_the_client_allows(attach, open_channel):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    await channel.put(b"1234")
    await channel.put(b"5678")
    ws = await attach(channel.channel_id, credit=6)

    assert await ws.receive_frame() == b"1234"
    await asyncio.sleep(0.05)
    assert not ws.has_pending_messages()
    # Left in the channel, for the next client if this one goes.
    assert channel.outbound_buffered_bytes == len(b"5678")

    await _grant(ws=ws, credit=2)
    assert await ws.receive_frame() == b"5678"


# The waiting message is replaced by one that needs more than the credit granted for it.
async def test_a_slow_client_of_a_latest_channel_gets_the_last_message(
    attach, open_channel
):
    channel = open_channel(
        direction=ChannelDirection.OUTPUT, delivery=ChannelDelivery.LATEST
    )
    ws = await attach(channel.channel_id, credit=2)
    await channel.put(b"1234")
    await asyncio.sleep(0.05)
    await channel.put(b"12345678")

    await _grant(ws=ws, credit=2)
    await asyncio.sleep(0.05)
    assert not ws.has_pending_messages()

    await _grant(ws=ws, credit=4)
    assert await ws.receive_frame() == b"12345678"
    assert channel.outbound_buffered_bytes == 0


async def test_disposing_an_attached_channel_closes_with_4410(
    attach, open_channel, services
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    ws = await attach(channel.channel_id)

    services.channels.dispose(channel_id=channel.channel_id)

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
    attach,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
):
    channel = open_channel(direction=ChannelDirection.OUTPUT)
    ws = await attach(channel.channel_id, client=spectator_client, credit=1024)
    await channel.put(b"delivered")
    assert await ws.receive_frame() == b"delivered"

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )
    await channel.put(b"withheld")

    assert await ws.wait_close_code() == 1008
    # Checked before taking: the message stays for whoever attaches next.
    assert channel.outbound_buffered_bytes == len(b"withheld")


@pytest.mark.parametrize("direction", [ChannelDirection.INPUT, ChannelDirection.OUTPUT])
async def test_an_idle_client_that_is_revoked_makes_way_for_another(
    attach,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
    monkeypatch,
    direction,
):
    monkeypatch.setattr(
        channels_websocket_service, "_SECONDS_BETWEEN_AUTHORIZATION_CHECKS", 0.05
    )
    channel = open_channel(direction=direction)
    ws = await attach(channel.channel_id, client=spectator_client)

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )

    assert await ws.wait_close_code() == 1008
    await _wait_until(predicate=lambda: not channel.is_attached)


@pytest.mark.parametrize(
    "send",
    [lambda ws: ws.send_bytes(b"withheld"), lambda ws: ws.send_json({"type": "end"})],
    ids=["message", "end"],
)
async def test_a_revoked_client_can_neither_send_nor_end_the_input(
    attach,
    spectator_client,
    services,
    open_channel,
    spectator_with_channels_permission,
    send,
):
    channel = open_channel(direction=ChannelDirection.INPUT)
    ws = await attach(channel.channel_id, client=spectator_client)

    await _revoke_channels_permission(
        services=services, role_id=spectator_with_channels_permission
    )
    await send(ws)

    assert await ws.wait_close_code() == 1008
    assert channel.inbound_state is ChannelInboundState.OPEN
    assert channel.inbound_buffered_bytes == 0
