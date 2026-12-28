import asyncio
import urllib.parse
import uuid

import pytest
import websockets
from websockets.utils import accept_key

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.exceptions import (
    WebsocketsChannelClosedError,
    WebsocketsChannelInputNotAcceptedError,
)
from consortium.framework.channels import (
    END_OF_STREAM,
    ChannelDirection,
    ChannelInboundState,
    ChannelSpec,
    OpenChannel,
)
from consortium.server.services import channels_websocket_service
from tests.api_client_tests.conftest import rest_api_as, serve_app

pytestmark = pytest.mark.anyio

# What only a real connection shows: the server's and the client's buffers, and
# connections that fail rather than close.


@pytest.fixture
async def open_channel(app):
    channels_service = app.state.services.channels_service

    def _open(direction: ChannelDirection, capacity: int = 1024) -> OpenChannel:
        return channels_service.open(
            spec=ChannelSpec(name="test", direction=direction, capacity=capacity),
            data={},
        )

    yield _open

    for channel in channels_service.list_channels():
        channels_service.dispose(channel_id=channel.channel_id)


async def _until_detached(channel: OpenChannel) -> None:
    async with asyncio.timeout(5):
        while channel.is_attached:
            await asyncio.sleep(0.01)


async def test_the_end_of_input_arrives_before_the_server_has_read_anything(
    admin_api, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT)

    async with WebsocketsChannelAPI(
        rest_api=admin_api, channel_id=channel.channel_id
    ) as channel_api:
        await channel_api.send(b"x" * 1024)
        await channel_api.end()

    await _until_detached(channel=channel)
    assert channel.inbound_state is ChannelInboundState.CLOSED
    assert await channel.get() == b"x" * 1024
    assert await channel.get() is END_OF_STREAM


async def test_a_client_that_leaves_while_it_waits_to_send_is_detached_at_once(
    admin_api, open_channel
):
    channel = open_channel(direction=ChannelDirection.INPUT)

    async with WebsocketsChannelAPI(
        rest_api=admin_api, channel_id=channel.channel_id
    ) as channel_api:
        await channel_api.send(b"x" * 1024)
        waiting = asyncio.create_task(channel_api.send(b"no space for this"))
        await asyncio.sleep(0.05)
        assert not waiting.done()

    with pytest.raises(WebsocketsChannelClosedError):
        await waiting
    await _until_detached(channel=channel)
    assert channel.inbound_state is ChannelInboundState.OPEN
    assert channel.inbound_buffered_bytes == 1024


async def test_a_connection_outlives_both_ends_not_reading(app, open_channel):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    messages = [bytes([number]) * 400 for number in range(10)]

    async def send(channel_api: WebsocketsChannelAPI) -> None:
        for message in messages:
            await channel_api.send(message)
        await channel_api.end()

    async def answer() -> None:
        for message in messages:
            await channel.put(message)
        await channel.close()

    async with (
        serve_app(app=app, ping_seconds=0.1) as port,
        rest_api_as(port, "admin") as rest_api,
        WebsocketsChannelAPI(
            rest_api=rest_api, channel_id=channel.channel_id
        ) as channel_api,
        asyncio.timeout(10),
        asyncio.TaskGroup() as task_group,
    ):
        task_group.create_task(send(channel_api=channel_api))
        task_group.create_task(answer())
        # Long enough for several pings to go unanswered.
        await asyncio.sleep(0.6)
        assert [message async for message in channel] == messages
        assert [message async for message in channel_api] == messages
        assert await channel_api.receive() is None


async def test_a_message_as_large_as_the_capacity_follows_a_small_one(
    admin_api, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    async with (
        WebsocketsChannelAPI(
            rest_api=admin_api, channel_id=channel.channel_id
        ) as channel_api,
        asyncio.timeout(5),
    ):
        for message in (b"small", b"x" * 1024, b"", b"x" * 1024):
            await channel_api.send(message)
            assert await channel.get() == message
            await channel.put(message)
            assert await channel_api.receive() == message


async def test_text_is_received_whole_however_it_was_split(admin_api, open_channel):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    async with (
        WebsocketsChannelAPI(
            rest_api=admin_api, channel_id=channel.channel_id
        ) as channel_api,
        asyncio.timeout(5),
    ):
        await channel_api.send_text("caf\u00e9\n")
        assert await channel.get() == b"caf\xc3\xa9\n"

        # Split inside a character, a byte that is not UTF-8, and an unfinished end.
        for message in (b"caf\xc3", b"\xa9 ", b"\xff", b"\xe2\x82"):
            await channel.put(message)
        await channel.close()
        pieces = [text async for text in channel_api.text()]

    assert "".join(pieces) == "caf\u00e9 \ufffd\ufffd"


async def test_json_values_are_received_as_sent(admin_api, open_channel):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    values = [{"pid": 4, "name": "caf\u00e9"}, [1, None], "text", False]
    async with (
        WebsocketsChannelAPI(
            rest_api=admin_api, channel_id=channel.channel_id
        ) as channel_api,
        asyncio.timeout(5),
    ):
        await channel.put(b"not JSON")
        for value in values:
            await channel_api.send_json(value)
            await channel.put(await channel.get())
        await channel.close()
        with pytest.raises(ValueError):
            await anext(channel_api.json())
        assert [value async for value in channel_api.json()] == values

        with pytest.raises(ValueError):
            await channel_api.send_json(float("nan"))


async def test_giving_up_waiting_loses_neither_messages_nor_credit(
    admin_api, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    async with WebsocketsChannelAPI(
        rest_api=admin_api, channel_id=channel.channel_id
    ) as channel_api:
        for _ in range(5):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(channel_api.receive(), timeout=0.01)
        await channel_api.send(b"x" * 1000)
        for _ in range(5):
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(channel_api.send(b"y" * 1000), timeout=0.01)

        async with asyncio.timeout(5):
            await channel.put(b"output")
            assert await channel_api.receive() == b"output"
            assert await channel.get() == b"x" * 1000
            await channel_api.send(b"z" * 1024)
            assert await channel.get() == b"z" * 1024


async def test_sending_where_no_input_is_taken_fails_and_stays_attached(
    admin_api, open_channel
):
    output = open_channel(direction=ChannelDirection.OUTPUT)
    ended = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    for channel in (output, ended):
        async with (
            WebsocketsChannelAPI(
                rest_api=admin_api, channel_id=channel.channel_id
            ) as channel_api,
            asyncio.timeout(5),
        ):
            if channel is ended:
                await channel_api.end()
            for operation in (channel_api.send(b"input"), channel_api.end()):
                with pytest.raises(WebsocketsChannelInputNotAcceptedError):
                    await operation
            await channel.put(b"output")
            assert await channel_api.receive() == b"output"


async def test_a_client_that_stops_reading_its_connection_is_detached(
    admin_api, open_channel, server_port, monkeypatch
):
    # Only a constant decides how long this takes, and a minute is too long for a test.
    monkeypatch.setattr(channels_websocket_service, "_SEND_TIMEOUT_SECONDS", 0.2)
    channel = open_channel(direction=ChannelDirection.OUTPUT, capacity=64 * 1024 * 1024)
    ticket = (await admin_api.issue_websocket_ticket()).ticket
    websocket = await websockets.connect(
        f"ws://127.0.0.1:{server_port}/api/ws/channels/{channel.channel_id}"
        f"?{urllib.parse.urlencode({'ticket': ticket})}",
        compression=None,
    )
    # As a suspended process does: it neither reads nor closes.
    websocket.transport.pause_reading()
    await websocket.send(f'{{"type": "credit", "bytes": {64 * 1024 * 1024}}}')
    # More than the operating system buffers for it.
    for _ in range(48):
        await channel.put(b"x" * 1024 * 1024)

    await _until_detached(channel=channel)

    assert channel.outbound_buffered_bytes > 0
    websocket.transport.abort()


async def test_input_arrives_in_full_while_the_server_answers_it(
    admin_api, open_channel
):
    channel = open_channel(direction=ChannelDirection.BIDIRECTIONAL)
    received = 0

    # Slower than the client, so messages and the end are still on their way when the
    # client is gone and an answer to it fails.
    async def answer() -> None:
        nonlocal received
        async for _ in channel:
            received += 1
            await asyncio.sleep(0.02)
            await channel.put(b"answer")

    async def read_answers(channel_api: WebsocketsChannelAPI) -> None:
        async for _ in channel_api:
            pass

    async with asyncio.timeout(20), asyncio.TaskGroup() as task_group:
        task_group.create_task(answer())
        async with WebsocketsChannelAPI(
            rest_api=admin_api, channel_id=channel.channel_id
        ) as channel_api:
            task_group.create_task(read_answers(channel_api=channel_api))
            for _ in range(60):
                await channel_api.send(b"x" * 100)
                await asyncio.sleep(0.005)
            await channel_api.end()

    assert received == 60


async def test_a_connection_given_up_on_is_not_a_normal_end(admin_api):
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        request = (await reader.readuntil(b"\r\n\r\n")).decode()
        key = next(
            line.split(": ")[1]
            for line in request.split("\r\n")
            if line.lower().startswith("sec-websocket-key")
        )
        writer.write(
            b"HTTP/1.1 101 Switching Protocols\r\n"
            b"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            b"Sec-WebSocket-Accept: " + accept_key(key).encode() + b"\r\n\r\n"
            # One message, then a frame no websocket may send. The client gives up on
            # the connection, as it does when the other end stops responding.
            b"\x82\x05part1" + b"\xff\x00"
        )
        await reader.read(1)
        writer.close()

    server = await asyncio.start_server(serve, "127.0.0.1", 0)
    async with server:
        # Only the websocket goes to this server: the ticket is a real one.
        admin_api.remote_port = server.sockets[0].getsockname()[1]
        channel_api = WebsocketsChannelAPI(rest_api=admin_api, channel_id=uuid.uuid4())
        await channel_api.connect()
        received = []
        with pytest.raises(WebsocketsChannelClosedError) as error:
            async for message in channel_api:
                received.append(message)

    assert received == [b"part1"]
    assert error.value.close_code == 1006
