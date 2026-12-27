# Channels WebSocket API Overview

A channel is a typed message queue between code on the server and one attached client.
It says what travels on it (a content type), which way (to the client, from the client
or both) and how much it buffers, and nothing about what it is for. Whatever opened the
channel tells you what its ID means: a task lists the channels opened for its capability
under `channels`, keyed by the name the capability declared them under. The server's
OpenAPI schema covers the two REST routes below, but not the websocket. From Python, use
[`WebsocketsChannelAPI`](../python-client.md#using-websocketschannelapi); from the
client, [`channel attach` and `task attach`](../../client-usage/agents/attaching-to-channels.md).

Everything here requires the `USE_CHANNELS_WEBSOCKET` permission. See
[Roles and Permissions](../../server-usage/roles-and-permissions.md).

## Finding channels

| Method | Path | Returns |
|---|---|---|
| `GET` | `/api/ws/channels` | Every open channel with its metadata |
| `GET` | `/api/ws/channels/{channel_id}` | One open channel's metadata, or 404 `CHANNEL_NOT_FOUND_ERROR` |

The metadata of a channel is its `channel_id`, `direction` (`OUTPUT`, `INPUT` or
`BIDIRECTIONAL`), `content_type` (`TEXT`, `TERMINAL`, `JSON` or `BINARY`), `capacity` in bytes, `delivery`, free-form `data`, the
state of each direction it carries (`outbound_state`, `inbound_state`, `null` for a
direction it does not carry), whether a peer `is_attached`, and the bytes buffered per
direction. The list is an inspection view: it shows what is open, attached or backed up.

## Attaching

1. `POST /api/ws/ticket` for a single-use ticket, exactly as for the
   [events websocket](../events-websockets-api/authentication.md). A ticket opens one
   connection, so attaching to three channels spends three tickets, and tickets are
   rate limited to 20 per minute.
2. Open a websocket to `/api/ws/channels/{channel_id}?ticket=TICKET`.

A channel has at most one peer at a time. Detaching (closing your socket) leaves the
channel open for the next peer.

## Messages

Every message is one binary websocket message, delivered whole and in order. The server
never decodes a channel: a `JSON` channel carries one JSON value per message, a `TEXT` or
`TERMINAL` channel carries chunks of UTF-8 text to concatenate, and a `BINARY` channel any
other bytes. A channel's content type describes its data, it does not guarantee it.

- **`OUTPUT`**: the server sends, you receive. Do not send anything.
- **`INPUT`**: you send, the server receives.
- **`BIDIRECTIONAL`**: both, on one socket.

A message larger than the channel's `capacity` can never be delivered, and the server accepts
at most 16 MiB from you in one message. When the server's
buffer for your direction is full, the server stops reading your socket until there is
space, so back pressure reaches you through TCP.

## Ending a direction

Only the sender of a direction ends it.

- The server ends its direction by closing the socket with `1000` once you have received
  everything it buffered.
- You end your direction by closing the socket with `1000`. On an `OUTPUT` channel a
  `1000` is simply a detach, since you were not sending.
- Closing with any other code (`1001` for example) only detaches.
- A connection whose session ended or whose permission was revoked only detaches,
  whatever code it closes with.

A websocket cannot half-close, so on a `BIDIRECTIONAL` channel the socket ends when
either direction ends. To continue the other direction, attach again. Attaching to a
channel with nothing left to do in any direction is accepted and closed with `1000` at
once.

A channel is disposed when a peer detaches and nothing can travel on it any more: the
server ended its direction, everything was received, and nothing on the server reads the
other. A finished task's input channels are disposed at once, its output channels when they
have been read, the task is deleted or its agent is removed. Channels exist only in the
server's memory. A task still lists the channels it had, but attaching to one that is gone
closes with `4404`.

## Close codes

| Situation | Code |
|---|---|
| Missing or invalid ticket, or no `USE_CHANNELS_WEBSOCKET` | Handshake refused (HTTP 403) |
| Permission revoked or session ended while connected | `1008` |
| The server's direction is drained | `1000` from the server |
| You ended your direction | `1000` from you |
| You detached | `1001` (or any code but `1000`) from you |
| The server is shutting down | `1012` |
| You sent a text message, or a binary message on an `OUTPUT` channel | `1003` |
| You sent a message larger than the channel's capacity or 16 MiB | `1009` |
| Server error | `1011` |
| No open channel has this ID | `4404` |
| Another peer is attached | `4409` |
| The channel was disposed, nothing on the server reads your direction any more, or your direction was already ended | `4410` |

Authorization is checked again before every message the server hands you and before
every message you send is delivered, once there is space for it, so a revoked connection
that is idle closes at its next message.

!!! warning "Reliable while attached"
    A message the server sent just before your socket dropped may be lost in flight, and
    a channel keeps no history beyond what is still buffered.
