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

## Sending and receiving

A channel's data travels in binary websocket messages, each delivered whole and in order. Text
messages control the connection: both sides use them to say how much the other may send, and a
client to say that its input is finished.

- **`OUTPUT`**: the server sends, you receive.
- **`INPUT`**: you send, the server receives.
- **`BIDIRECTIONAL`**: both, on one connection.

A channel buffers up to its `capacity` in each direction, whether or not a client is attached. A
message larger than that can never be delivered.

[Writing a Channel Client](writing-a-channel-client.md) specifies the protocol, with every
message, every close code and an example client.

## How channels end

Each direction is ended only by whoever sends on it: the output by the server, the input by a
client that says so. A client that disconnects ends nothing, so the next one can go on.

A channel is disposed when a peer detaches and nothing can travel on it any more: the
server ended its direction, everything was received, and nothing on the server reads the
other. A finished task's input channels are disposed at once, its output channels when they
have been read, the task is deleted or its agent is removed. Channels exist only in the
server's memory. A task still lists the channels it had, but attaching to one that is gone
closes with `4404`.

!!! warning "Reliable while attached"
    A message the server sent just before your socket dropped may be lost in flight, and
    a channel keeps no history beyond what is still buffered.
