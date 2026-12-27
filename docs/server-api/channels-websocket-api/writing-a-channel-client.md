# Writing a Channel Client

This page specifies what travels over `/api/ws/channels/{channel_id}`, for a client in any
language. In Python, [`WebsocketsChannelAPI`](../python-client.md#using-websocketschannelapi)
does all of this for you. Read the
[overview](channels-websocket-api-overview.md) first for what a channel is.

## The connection at a glance

A channel's data travels in **binary** messages. **Text** messages control the connection and
hold one JSON object each. There are two:

| Control message | Sent by | Meaning |
|---|---|---|
| `{"type": "credit", "bytes": 65536}` | Client and server | You may send me this many more bytes of data |
| `{"type": "end"}` | Client | My input is finished |

Nobody sends data without credit. This is a whole session on a `BIDIRECTIONAL` channel with a
capacity of 2 MiB, whose capability reverses what it reads:

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    C->>S: {"type": "credit", "bytes": 2097152}
    S->>C: {"type": "credit", "bytes": 2097152}
    Note over C,S: Both may now send 2 MiB
    C->>S: data: "hello" and a newline, 6 bytes
    Note right of S: The capability reads it
    S->>C: {"type": "credit", "bytes": 6}
    S->>C: data: "olleh" and a newline, 6 bytes
    Note left of C: The client shows it
    C->>S: {"type": "credit", "bytes": 6}
    C->>S: {"type": "end"}
    Note over C,S: No more input, but the output goes on
    S->>C: data: "Reversed 1 line" and a newline
    S->>C: close with 1000
```

## Connecting

1. `GET /api/ws/channels/{channel_id}` for the channel's `direction` and `capacity`.
2. `POST /api/ws/ticket` for a single-use ticket.
3. Open the websocket: `ws://localhost:9999/api/ws/channels/{channel_id}?ticket=TICKET`, or
   `wss://` for a server that uses TLS.
4. Unless the channel is `INPUT`, send credit for the output: the channel's `capacity`.
5. Start reading, and keep reading until the connection closes.

The requests in steps 1 and 2 are authenticated as every REST request is, see
[Authentication](../rest-api/authentication.md).

## Data

Each binary message is one message of the channel, whole and in order. What it holds depends on
the channel's `content_type`:

| `content_type` | A message holds |
|---|---|
| `TEXT` | Part of a UTF-8 text. Join the messages: a line, and even a character, may continue in the next one |
| `TERMINAL` | The same, for the output of a terminal program, or the keys typed into one |
| `JSON` | One complete JSON value |
| `BINARY` | Any other bytes |

The server passes data on without looking at it, so do not rely on it being valid.

## Credit

Credit says how much more data one side may send. It keeps a fast sender from filling the
memory of a slow receiver, without holding up anything else on the connection. The two
directions are counted separately and work alike:

- A sender starts with no credit. Credit messages **add** to what it has.
- Each data message uses its length in bytes, before any websocket compression. An **empty
  message uses 1**.
- A sender without enough credit for a message waits for more. It does not split the message or
  send part of it.
- Control messages use no credit and need none.

### When you send

- Wait for the server's first credit message. It says how much space the channel has, which can
  be less than its capacity if earlier input was not read yet.
- Afterwards the server sends credit as the capability reads. It is not an answer to your
  messages: one credit message can cover many of them, and it can take minutes if the capability
  is busy. How much it sends at a time may change, so only count.
- Sending more than your credit closes the connection with `1009`. So does a message of more than
  16 MiB, whatever the credit.
- A message larger than the channel's `capacity` can never be sent. Split it if the content type
  allows that.

This client has 5 MiB to send to a channel with a capacity of 2 MiB, in messages of 512 KiB
(524288 bytes):

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    participant P as Capability
    S->>C: {"type": "credit", "bytes": 2097152}
    C->>S: 4 data messages of 512 KiB
    Note over C: No credit left, so it waits
    Note over P: Busy for a minute
    S->>P: first message
    S->>C: {"type": "credit", "bytes": 524288}
    C->>S: 1 data message of 512 KiB
    Note over C,S: And so on, until everything was sent
    C->>S: {"type": "end"}
    S->>P: the remaining messages, then the end of the input
```

No credit comes at all if the input was already ended. The channel's `inbound_state` is `OPEN`
while it takes input.

### When you receive

- Grant the channel's `capacity` when you connect. With less, a message larger than what you
  granted never arrives, and nothing tells you.
- When you are done with a message, grant its length again (1 for an empty one). You can add up
  several messages, but grant everything you owe once you have nothing left to handle.
- `bytes` must be greater than 0. Credit on an `INPUT` channel is refused.

!!! warning "Read while you send"
    Credit arrives on the same connection as data, so a client has to read and send at the same
    time. One that sends everything first and reads afterwards stops once its first credit is
    used up. One that stops reading while it waits misses the server's pings, and is
    disconnected.

## Ending and detaching

| What happens | How | Effect |
|---|---|---|
| You finish the input | Send `{"type": "end"}` after your last message | The capability reads what you sent before, then sees the end. You stay connected for the rest of the output. An `INPUT` channel has nothing left to do, so the server closes it with `1000` |
| You detach | Close the websocket, with any code | Nothing ends. You or someone else can attach later and go on |
| The server finishes the output | It closes with `1000` | You have received everything |

`end` arrives even if the capability has not read your data yet, so you can send it and
disconnect right away.

Losing the connection is the same as detaching. An upload that was cut off is therefore never
mistaken for a complete one: only `end` completes it.

If the server finishes the output of a `BIDIRECTIONAL` channel that still takes input, attach
again to go on sending. A message you were sending at that moment may be lost.

## Close codes

| Code | Why the server closed the connection |
|---|---|
| `1000` | Everything is done: you received all output, or ended the input of an `INPUT` channel |
| `1003` | You sent a text message that is not a valid control message, or data, credit or `end` for a direction the channel does not have |
| `1008` | Your session ended or lost the `USE_CHANNELS_WEBSOCKET` permission |
| `1009` | You sent more than your credit, or a message of more than 16 MiB |
| `1011` | The server failed, or got no answer to its pings |
| `1012` | The server is shutting down |
| `4404` | No open channel has this ID |
| `4409` | Someone else is attached |
| `4410` | The channel was disposed while you were attached, or you sent data although nothing reads it any more or the input was already ended |

A missing or invalid ticket, or a user without the permission, is refused before the websocket
opens, with HTTP status 403.

The server checks your session and permission at every message in either direction, so a
connection that is idle is closed at the next one.

The server pings every 20 seconds and closes the connection if no reply arrives within 20 more.
Websocket libraries answer pings by themselves, as long as you keep reading. A client that takes
nothing off the connection for a minute while the server has something to send is dropped without
a close code.

## Example

This client works for every channel. It prints the output, and sends two lines if the channel
takes input. It needs `requests` and `websockets`.

```py title="channel_client.py"
import asyncio
import json
import sys

import requests
import websockets

SERVER = "localhost:9999"
CHANNEL_ID = sys.argv[1]
INPUT = [b"first line\n", b"second line\n"]


def cost(message: bytes) -> int:
    return max(len(message), 1)


def prepare() -> tuple[dict, str]:
    login = requests.post(
        f"http://{SERVER}/api/login", data={"username": "admin", "password": "admin"}
    )
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    channel = requests.get(
        f"http://{SERVER}/api/ws/channels/{CHANNEL_ID}", headers=headers
    )
    channel.raise_for_status()
    ticket = requests.post(f"http://{SERVER}/api/ws/ticket", headers=headers)
    return channel.json(), ticket.json()["ticket"]


async def main() -> None:
    channel, ticket = prepare()
    credit = 0  # (1)
    credit_changed = asyncio.Condition()

    async with websockets.connect(
        f"ws://{SERVER}/api/ws/channels/{CHANNEL_ID}?ticket={ticket}", max_size=None
    ) as websocket:

        async def grant(amount: int) -> None:
            await websocket.send(json.dumps({"type": "credit", "bytes": amount}))

        async def send_input() -> None:
            nonlocal credit
            for message in INPUT:
                async with credit_changed:  # (2)
                    await credit_changed.wait_for(lambda: credit >= cost(message))
                    credit -= cost(message)
                await websocket.send(message)
            await websocket.send(json.dumps({"type": "end"}))

        if channel["direction"] != "INPUT":
            await grant(channel["capacity"])  # (3)
        sender = None
        if channel["inbound_state"] == "OPEN":
            sender = asyncio.create_task(send_input())

        async for message in websocket:  # (4)
            if isinstance(message, str):
                async with credit_changed:
                    credit += json.loads(message)["bytes"]
                    credit_changed.notify_all()
            else:
                sys.stdout.buffer.write(message)
                sys.stdout.buffer.flush()
                await grant(cost(message))  # (5)

        if sender is not None:
            sender.cancel()  # (6)


asyncio.run(main())
```

1. What the server allows this client to send.
2. Waits until the server has space for the whole message.
3. The server may now send as much as the channel can hold.
4. Reads for as long as the connection is open, while `send_input` runs in a task of its own.
   The loop ends when the server closes with `1000`, and raises `ConnectionClosedError` for the
   other codes.
5. The message was handled, so the server may send as much again.
6. The server can close the connection while the client still waits for credit.
