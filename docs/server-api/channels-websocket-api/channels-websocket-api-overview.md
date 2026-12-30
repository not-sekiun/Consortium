# Channels WebSocket API Overview

A channel is a typed message queue between server-side code and a single attached client.
Each channel defines a `content_type`, a `direction` (`OUTPUT`, `INPUT`, or
`BIDIRECTIONAL`), and a per-direction buffer `capacity`, without imposing application-level
semantics on the messages it carries. Meaning comes from the component that opened the
channel: for example, an agent task lists the channels opened by its capability under
`channels`, keyed by the names declared on the capability.

The server's OpenAPI schema documents the two REST inspection routes below, not the
WebSocket wire protocol. From the interactive client, use
[`channel attach` and `task attach`](../../client-usage/agents/attaching-to-channels.md).

All channel REST endpoints and WebSocket connections require the `USE_CHANNELS_WEBSOCKET`
permission. See [Roles and Permissions](../../server-usage/roles-and-permissions.md).

!!! tip "Calling the Channels WebSocket API from Python"
    If you want a ready-made async client with automatic ticket minting and credit-based
    flow control, see
    [`consortium.api.channels.WebsocketsChannelAPI`](../python-client/channel-client.md).

## Inspecting open channels

| Method | Path | Response |
|---|---|---|
| `GET` | `/api/ws/channels` | List of all currently open channels and their metadata |
| `GET` | `/api/ws/channels/{channel_id}` | Metadata for one open channel, or `404` (`CHANNEL_NOT_FOUND_ERROR`) |

Each channel metadata object contains:

| Field | Description |
|---|---|
| `channel_id` | UUID identifying the channel |
| `direction` | `OUTPUT`, `INPUT`, or `BIDIRECTIONAL` |
| `content_type` | `TEXT`, `TERMINAL`, `JSON`, or `BINARY` |
| `capacity` | Maximum buffer size per direction, in bytes |
| `delivery` | `RELIABLE` (every message is kept until it is read, and the server waits once `capacity` is reached) or `LATEST` (only the last unread message is kept). `LATEST` channels are always `OUTPUT` |
| `data` | Arbitrary JSON metadata attached by the component that opened the channel |
| `outbound_state` | State of the server-to-client direction, or `null` for `INPUT` channels |
| `inbound_state` | State of the client-to-server direction, or `null` for `OUTPUT` channels |
| `is_attached` | Whether a client is currently attached |
| `outbound_buffered_bytes` | Bytes currently buffered for the client, or `null` for `INPUT` channels |
| `inbound_buffered_bytes` | Bytes currently buffered for the server, or `null` for `OUTPUT` channels |

## Connecting

1. Obtain a single-use ticket from `POST /api/ws/tickets` using the same flow as the
   [Events WebSocket API](../events-websockets-api/authentication.md). Each WebSocket
   connection consumes one ticket (attaching to three channels consumes three tickets),
   and ticket issuance is rate-limited to 20 requests per minute.
2. Open a WebSocket connection to `/api/ws/channels/{channel_id}?ticket=TICKET`.

Only one client can be attached to a channel at a time. Closing the WebSocket detaches
the client and leaves the channel open so another client can attach later.

## Framing and directions

Channel payloads are sent as binary WebSocket frames, delivered intact and in order. Text
WebSocket frames carry JSON control messages for credit-based flow control and for
signaling end of client input.

- **`OUTPUT`**: server sends to client.
- **`INPUT`**: client sends to server.
- **`BIDIRECTIONAL`**: both directions share one WebSocket connection.

Each direction buffers up to `capacity` bytes regardless of whether a client is attached.
A message larger than `capacity` cannot fit in the buffer and cannot be delivered. A
`LATEST` channel buffers one message instead: a new one replaces it if it is still unread.

See [Writing a Channel Client](writing-a-channel-client.md) for the wire protocol,
flow-control rules, close codes, and a complete client example.

## Lifecycle and disposal

Each direction is closed only by its sender: the server closes outbound output, and a
client closes inbound input by sending an `end` control message. Disconnecting the
WebSocket does not close either direction, allowing a subsequent client to resume.

The server disposes of a channel once no client is attached and no further messages can be
exchanged: the outbound direction (if any) is closed and drained, and no server-side
consumer remains for the inbound direction (if any).

For task channels:

- `INPUT` channels are disposed immediately when the task finishes.
- `OUTPUT` channels remain open until their buffered data is drained and the client
  detaches, the task is deleted, or the owning agent is removed.

Channels exist only in server memory and do not survive a server restart. Task records
continue to list the channels they opened, but attempting to attach to a disposed channel
closes the WebSocket with code `4404`.

!!! warning "Message delivery across disconnects"
    Messages sent by the server immediately before a connection drops may be lost in
    transit. Channels do not retain history beyond what is currently buffered.
