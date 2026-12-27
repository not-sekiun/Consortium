import asyncio

import pytest
from websockets.utils import accept_key

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.exceptions import WebsocketsChannelClosedError
from consortium.framework.channels import ChannelDirection, ChannelSpec

pytestmark = pytest.mark.anyio

# What only a real connection shows: the server's and the client's buffers, and
# connections that fail rather than close.


async def test_input_arrives_in_full_while_the_server_answers_it(app, admin_api):
    channel = app.state.services.channels_service.open(
        spec=ChannelSpec(
            name="test", direction=ChannelDirection.BIDIRECTIONAL, capacity=1024
        ),
        data={},
    )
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
        while await channel_api.receive() is not None:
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
        channel_api = WebsocketsChannelAPI(rest_api=admin_api, channel_id="any")
        await channel_api.connect()
        assert await channel_api.receive() == b"part1"
        with pytest.raises(WebsocketsChannelClosedError) as error:
            await channel_api.receive()

    assert error.value.close_code == 1006
