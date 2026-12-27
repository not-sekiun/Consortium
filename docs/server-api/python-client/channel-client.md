# Channel Client (`WebsocketsChannelAPI`)

`WebsocketsChannelAPI` attaches to a single open channel (see the
[Channels WebSocket API overview](../channels-websocket-api/channels-websocket-api-overview.md)
for channel concepts and lifecycle). Pass a connected `RestAPI` instance (used to mint
single-use tickets and inherit host, port, and TLS settings) along with the target
`channel_id`, such as one from a task's `channels` mapping:

```python
import asyncio

from consortium.api.channels import WebsocketsChannelAPI
from consortium.api.rest import RestAPI


async def main() -> None:
    async with RestAPI(
        username="admin",
        password="admin",
        remote_host="127.0.0.1",
        remote_port=9999,
    ) as rest_api:
        task = await rest_api.get_agent_task_by_task_id(task_id="<task_id>")
        stdout = task.channels["stdout"]
        async with WebsocketsChannelAPI(
            rest_api=rest_api, channel_id=stdout.channel_id
        ) as channel:
            async for text in channel.text():
                print(text, end="")


if __name__ == "__main__":
    asyncio.run(main())
```

The loop ends once the server has ended the output and you have received all of it. If
the connection fails instead, you get everything that arrived first, and then
`WebsocketsChannelClosedError` is raised.

## Receiving and sending

Choose the methods that match the channel's `content_type`. The client does not check it:

| `content_type` | Receive until the output ends | Send one message |
|---|---|---|
| `TEXT`, `TERMINAL` | `async for text in channel.text()` | `await channel.send_text(text)` |
| `JSON` | `async for value in channel.json()` | `await channel.send_json(value)` |
| `BINARY`, or any type as raw `bytes` | `async for message in channel` | `await channel.send(message)` |

- **`text()`** yields pieces to join, and one may end in the middle of a line. A character
  split across two messages is put back together. Bytes that are not UTF-8 become
  `U+FFFD`.
- **`json()`** yields one value per message. It raises `ValueError` for a message that is
  not valid JSON. Call it again to go on with the next message.
- **`send_text()`** adds nothing to the text. A capability that reads lines needs the
  newline at the end of each.

Sending waits while the server has not granted enough credit for the message.

| Method | Description |
|---|---|
| `await channel.receive()` | Returns one message as `bytes`, or `None` once the output has ended |
| `await channel.end()` | Ends the client's input while remaining attached to receive any remaining output |
| `await channel.disconnect()` | Detaches and leaves the channel open for another client (called automatically on exiting `async with`) |

## Sending and receiving at the same time

On a `BIDIRECTIONAL` channel, send and receive in separate asyncio tasks. Sending may wait
for the server to read, while the server waits for you to receive its output:

```python
async def send_lines(channel: WebsocketsChannelAPI) -> None:
    for line in ("hello", "world"):
        await channel.send_text(f"{line}\n")
    await channel.end()


async with (
    WebsocketsChannelAPI(rest_api=rest_api, channel_id=channel_id) as channel,
    asyncio.TaskGroup() as task_group,
):
    task_group.create_task(send_lines(channel=channel))
    async for text in channel.text():
        print(text, end="")
```

## When the connection closes

`WebsocketsChannelClosedError` carries the close code in `.close_code`, for example `4409`
when another client is already attached. See the
[close codes](../channels-websocket-api/writing-a-channel-client.md#close-codes) for all of
them. Sending on a channel that does not accept input, or whose input has already ended,
raises `WebsocketsChannelInputNotAcceptedError`.
