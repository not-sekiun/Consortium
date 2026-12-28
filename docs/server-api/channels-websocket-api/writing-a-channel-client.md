# Writing a Channel Client

This page specifies the wire protocol for `/api/ws/channels/{channel_id}` for custom
clients in any language. From Python,
[`WebsocketsChannelAPI`](../python-client/channel-client.md) implements this
protocol directly. See the [Channels WebSocket API overview](channels-websocket-api-overview.md)
for channel concepts and REST discovery endpoints.

## Wire protocol

Channel data travels in **binary** WebSocket frames. Connection control messages travel in
**text** WebSocket frames, with one JSON object per frame:

| Control message | Sender | Description |
|---|---|---|
| `{"type": "credit", "bytes": 65536}` | Client and server | Grants the peer permission to send `bytes` additional bytes of binary data (`bytes > 0`) |
| `{"type": "end"}` | Client | Signals that the client will send no more inbound data |

Both sides start with zero send credit and must receive credit before sending binary
frames. The following diagram shows a complete exchange on a `BIDIRECTIONAL` channel with
a 2 MiB capacity whose capability reverses each input line:

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    C->>S: {"type": "credit", "bytes": 2097152}
    S->>C: {"type": "credit", "bytes": 2097152}
    Note over C,S: Each side has 2 MiB of send credit
    C->>S: binary: "hello" + newline (6 bytes)
    Note right of S: Capability reads message
    S->>C: {"type": "credit", "bytes": 6}
    S->>C: binary: "olleh" + newline (6 bytes)
    Note left of C: Client processes message
    C->>S: {"type": "credit", "bytes": 6}
    C->>S: {"type": "end"}
    Note over C,S: Inbound closed, outbound remains open
    S->>C: binary: "Reversed 1 line" + newline
    S->>C: close (1000)
```

## Connection sequence

1. Request `GET /api/ws/channels/{channel_id}` to retrieve the channel's `direction`,
   `capacity`, and direction states (`inbound_state`, `outbound_state`).
2. Request `POST /api/ws/tickets` to obtain a single-use WebSocket ticket.
3. Connect to `ws://localhost:9999/api/ws/channels/{channel_id}?ticket=TICKET` (use
   `wss://` when the server is configured for TLS).
4. If the channel has an outbound direction (`OUTPUT` or `BIDIRECTIONAL`), send an
   initial `credit` message equal to the channel's `capacity`.
5. Start reading frames immediately and continue reading until the connection closes.

Steps 1 and 2 authenticate with a REST Bearer token; see
[Authentication](../rest-api/authentication.md).

## Binary data frames

Each binary frame carries one channel message, delivered intact and in order. The
channel's `content_type` describes how to interpret the payload:

| `content_type` | Payload format |
|---|---|
| `TEXT` | Chunk of a UTF-8 text stream. Concatenate consecutive messages; lines and multi-byte UTF-8 sequences may span message boundaries |
| `TERMINAL` | Chunk of a UTF-8 terminal byte stream (terminal program output or raw keystrokes). Follows the same concatenation rules as `TEXT` |
| `JSON` | One complete JSON value per message |
| `BINARY` | Arbitrary binary data |

The server forwards binary frames without inspecting or validating their contents.
Validate and sanitize payloads before parsing or rendering them.

## Flow control

Credit-based flow control prevents a fast sender from exhausting the receiver's memory
without blocking control frames or the opposite direction. Inbound and outbound credit are
tracked independently and follow the same rules:

- Both sides begin with `0` credit. Each received `credit` message adds to the available
  balance.
- Each binary frame consumes `max(len(message), 1)` bytes of credit, measured before any
  WebSocket compression. An empty (0-byte) binary frame consumes `1` byte of credit.
- If the available credit is smaller than the cost of the next message, the sender must
  wait for more credit rather than splitting the message.
- Text control messages neither consume nor require credit.

### Sending (client to server)

- Wait for the server's initial `credit` message before sending data. Its value reflects
  the currently available space in the inbound buffer, which may be less than `capacity`
  if unread input from a prior attachment is still buffered.
- The server issues additional `credit` messages as the capability reads from the buffer.
  Credit messages do not correspond one-to-one with sent messages: a single grant may
  cover multiple messages, grant sizes may vary, and grants may pause while the capability
  is busy. Maintain a running credit balance rather than assuming fixed grant sizes.
- Sending more bytes than your available credit closes the connection with `1009`. Sending
  a single binary frame larger than 16 MiB also closes the connection with `1009`,
  regardless of available credit.
- A message larger than the channel's `capacity` can never fit in the server buffer and
  cannot be sent. Split large payloads into smaller messages where the content type allows
  it.

The following sequence sends 5 MiB in 512 KiB (524,288-byte) messages over a channel with a
2 MiB capacity:

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    participant P as Capability
    S->>C: {"type": "credit", "bytes": 2097152}
    C->>S: 4 binary messages (512 KiB each)
    Note over C: Credit exhausted, waiting for more
    Note over P: Processing previous work
    S->>P: delivers 1st message
    S->>C: {"type": "credit", "bytes": 524288}
    C->>S: 1 binary message (512 KiB)
    Note over C,S: Continues until all messages are sent
    C->>S: {"type": "end"}
    S->>P: delivers remaining messages, then end of stream
```

If the inbound direction has already been closed, the server does not send any credit.
Check `inbound_state == "OPEN"` in the channel metadata to determine whether the channel
still accepts input.

### Receiving (server to client)

- Send an initial `credit` equal to the channel's `capacity` upon connecting. Granting
  less than `capacity` can stall delivery if the server has a message larger than the
  granted credit.
- After handling a received binary frame, grant its cost (`max(len(message), 1)`) back to
  the server. You may batch credit across multiple messages, but flush all accumulated
  credit once caught up so subsequent large messages are not blocked.
- `bytes` must be greater than `0`. Sending `credit` on an `INPUT`-only channel closes the
  connection with `1003`.

!!! warning "Read and write concurrently"
    Because `credit` frames arrive on the same WebSocket connection as outbound data,
    clients must read and write concurrently. A client that waits to finish sending before
    reading will deadlock as soon as its initial credit runs out. A client that stops
    reading while waiting will also miss server pings and be disconnected.

## Closing and detaching

| Action | Mechanism | Behavior |
|---|---|---|
| End client input | Send `{"type": "end"}` after the last binary frame | The capability receives all prior messages followed by end of stream. On `BIDIRECTIONAL` channels, the connection stays open for remaining output; on `INPUT` channels, the server closes with `1000` |
| Detach | Close the WebSocket with any close code | Neither direction is closed; the same or another client can attach later and resume |
| Server finishes output | Server closes the WebSocket with `1000` | All outbound messages have been delivered |

The server processes `end` in order behind any previously sent binary frames even if the
capability has not yet read them, so a client may send `end` and disconnect immediately.

An unexpected connection drop is treated the same as detaching. An interrupted transfer is
not treated as complete unless `end` is received.

On a `BIDIRECTIONAL` channel, if the server closes the outbound direction while inbound is
still `OPEN`, the server closes the WebSocket with `1000`. Attach again to continue
sending input. An inbound message in transit when the connection closes may be lost.

## Close codes

| Code | Reason |
|---|---|
| `1000` | Normal completion: all outbound data was delivered, or inbound input ended on an `INPUT` channel |
| `1003` | Invalid JSON control frame, or data, `credit`, or `end` sent for a direction the channel does not support |
| `1008` | User session ended or lost the `USE_CHANNELS_WEBSOCKET` permission |
| `1009` | Sent binary data exceeded available credit, or a single frame exceeded 16 MiB |
| `1011` | Internal server error, or no pong received in response to server pings |
| `1012` | Server is shutting down |
| `4404` | No open channel exists with the requested ID |
| `4409` | Another client is already attached to the channel |
| `4410` | Channel was disposed while attached, or binary data was sent after inbound closed or after the server-side consumer exited |

A missing or invalid ticket, or a user lacking `USE_CHANNELS_WEBSOCKET`, is rejected
before the WebSocket upgrade completes with HTTP `403`.

The server re-verifies the user's session and `USE_CHANNELS_WEBSOCKET` permission on every
message in either direction and every 5 seconds, so a connection whose authorization has
been revoked is closed even if it is idle.

The server sends WebSocket pings every 20 seconds and closes the connection (`1011`) if no
pong arrives within 20 seconds. Most WebSocket libraries reply to pings automatically as
long as the read loop stays active. If a client stops reading for 60 seconds while the
server has data to write, the server drops the connection without sending a close frame.

## Example client

The following example works with any channel direction. It writes received outbound bytes
to `stdout` and sends two lines if the channel accepts input. It requires `requests` and
`websockets`.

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
    ticket = requests.post(f"http://{SERVER}/api/ws/tickets", headers=headers)
    return channel.json(), ticket.json()["ticket"]


async def main() -> None:
    channel, ticket = prepare()
    credit = 0  # (1)!
    credit_changed = asyncio.Condition()

    async with websockets.connect(
        f"ws://{SERVER}/api/ws/channels/{CHANNEL_ID}?ticket={ticket}", max_size=None
    ) as websocket:

        async def grant(amount: int) -> None:
            await websocket.send(json.dumps({"type": "credit", "bytes": amount}))

        async def send_input() -> None:
            nonlocal credit
            for message in INPUT:
                async with credit_changed:  # (2)!
                    await credit_changed.wait_for(lambda: credit >= cost(message))
                    credit -= cost(message)
                await websocket.send(message)
            await websocket.send(json.dumps({"type": "end"}))

        if channel["direction"] != "INPUT":
            await grant(channel["capacity"])  # (3)!
        sender = None
        if channel["inbound_state"] == "OPEN":
            sender = asyncio.create_task(send_input())

        async for message in websocket:  # (4)!
            if isinstance(message, str):
                async with credit_changed:
                    credit += json.loads(message)["bytes"]
                    credit_changed.notify_all()
            else:
                sys.stdout.buffer.write(message)
                sys.stdout.buffer.flush()
                await grant(cost(message))  # (5)!

        if sender is not None:
            sender.cancel()  # (6)!


asyncio.run(main())
```

1. Remaining send credit granted by the server.
2. Wait until the server has granted enough credit for the entire message.
3. Grant initial receive credit equal to the channel's `capacity`.
4. Read frames until the connection closes while `send_input` runs concurrently. The loop
   exits normally on close code `1000` and raises `ConnectionClosedError` for other codes.
5. Replenish credit after processing the message.
6. Cancel the sender task if the server closes the connection while `send_input` is still
   waiting for credit.
