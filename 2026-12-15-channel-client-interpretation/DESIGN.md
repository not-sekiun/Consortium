# Channels: framework primitive, transport and client interpretation

Status: **preliminary**. Revised 2026-12-21 on `feature/capability-channels`. Supersedes
the 2026-12-15 draft, which scoped channels to a task and put every channel of a task on
one multiplexed websocket, and the 2026-12-20 revision, which carried a `source` owner
tag, raw byte streams and channel lifecycle events.

## Goal

A channel is a typed message queue between server-side code and an attached client, in
the spirit of a Go channel. It advertises everything about its content and nothing about
its domain:

- **what** travels on it: the content type of each message,
- **which way**: send, receive, or both,
- **how**: delivery semantics and capacity,
- **its state**: open or closed, whether a peer is attached, how much is buffered.

It never says what it is *for*. "The control channel of task X" or "the input of chat
room Y" is meaning that belongs to the entity that opened the channel and to whoever it
hands the channel id to. They coordinate that between themselves, through their own API
contract, documentation or returned metadata. The framework imposes no wire protocol on
the messages and the server never decodes them.

Any server-side producer can open a channel: a capability for a running task, a plugin, a
listener. Capabilities are one user of the primitive and get no special path.

## Where channels stand today

What `feature/capability-channels` provides:

- `Channel(name, direction, content_type="text/plain")` declared as a class-level set on a
  capability (`consortium/framework/agents/channels.py`), validated and turned into a
  name-keyed dict in `BaseAgentCapability.__init_subclass__`, published under `"channels"`
  in capability metadata.
- One `ChannelBuffer` per declared channel per task, created in
  `BaseAgentCapability.__init__` (`self.channels: dict[str, ChannelBuffer]`), shared by
  reference with `TaskRuntime.channels`.
- `ChannelBuffer` is a `MemoryBoundedBuffer[bytes]` capped at
  `CHANNEL_BUFFER_MEMORY_LIMIT` (2 MiB) that blocks the producer when full.
- Graceful shutdown at capability teardown; immediate shutdown on task deletion or agent
  removal via `TaskRuntime.detach()` and `TasksService._shutdown_buffers`.

What it does not provide: any consumer. Nothing outside the capability reads or writes a
buffer, so an OUTPUT channel blocks its capability at 2 MiB and an INPUT channel never
receives anything.

## Design

### 1. Channels carry messages

Each `put` is one message and is delivered as one websocket binary frame. Websocket
preserves message boundaries, so the client receives exactly the messages the producer
wrote. This is what makes delivery modes meaningful (a "latest" or "drop oldest" policy
needs elements to keep or drop) and removes the need for in-band framing: a JSON channel
carries one JSON value per message, a video channel one frame per message, and a text
channel's client simply concatenates.

A single message larger than the channel's capacity cannot fit and is refused with an
error on `put`, never split.

### 2. Declaration and open channel are separate things

- **`ChannelSpec`** (today's `Channel`, renamed, no alias): an inert description.
  - `name`: the key a declaring capability uses in `self.channels`. It is the declarer's
    label, not part of the open channel's identity.
  - `direction`: `OUTPUT` (server sends, client receives), `INPUT` (client sends, server
    receives) or `BIDIRECTIONAL` (both, on one socket).
  - `content_type`: MIME type of each message.
  - `capacity`: maximum buffered bytes per direction, default
    `CHANNEL_BUFFER_MEMORY_LIMIT` (2 MiB).
  - `delivery`: `RELIABLE` only in phase 1 (block the sender when full). Further modes
    arrive in phase 4.
- **`OpenChannel`**: a live channel. It holds a server-assigned `channel_id` (UUID), its
  spec, its `data`, one `ChannelBuffer` per direction it carries, its open or closed
  state and whether a peer is attached. Server-side code uses `put` and `get` on it;
  which of the two is allowed follows from the direction.
- **`data`**: a free-form `dict[str, JsonValue]` set by the opener, like an agent's
  `agent_data`. It is a grab bag for diagnostics and for extensions that want to attach
  their own metadata. The framework never interprets it, never filters on it and never
  consults it for authorization. Where the framework itself has metadata worth
  publishing, it adds typed fields to `OpenChannel` instead of keys in `data`.
- Both types move out of `framework/agents/` into `consortium/framework/channels/`,
  because nothing about them is agent specific.

### 3. Close and dispose are different operations

- **Close** ends the stream, like Go's `close(ch)`. Only the sender closes. A closed
  channel stays readable: the reader drains what is buffered and then sees end of
  stream.
  - On an OUTPUT channel the server-side producer closes.
  - On an INPUT channel the attached client closes, by closing its socket with `1000`.
    Any other disconnect (`1001`, an abnormal drop) only detaches the client and leaves
    the channel open for another writer.
  - On a BIDIRECTIONAL channel a websocket cannot half-close, so closing the socket from
    either side ends both directions. An extension that needs half-close on a
    bidirectional channel coordinates it in-band through its own protocol. The framework
    documents this hazard and does not solve it. The framework's own declared channels
    are one-way.
- **Dispose** removes the channel from the registry, discards anything still buffered
  and closes an attached socket with `4410`. Only the opener disposes. A task's channels
  are disposed when the task is deleted or its agent removed, not when the capability
  finishes, so a reader that attaches after a fast task has ended still receives its
  output.

A websocket handler never closes or disposes a channel on its own account: a client
disconnecting from an OUTPUT channel only detaches.

### 4. `ChannelsService`

Owns the open channels in a dict keyed by `channel_id`. The websocket route receives only
an id, so an id-to-channel lookup is the mechanism itself, not extra machinery. It
publishes no events: the domain that opened a channel announces it through its own
events and metadata.

- `open(spec, data) -> OpenChannel`: registers the channel. Synchronous, since
  registration is a dict insert, so a capability can call it from `__init__`.
- `close(channel_id)`: ends the server-side sending direction (OUTPUT, or the outbound
  half of BIDIRECTIONAL).
- `dispose(channel_id)`: removes the channel and discards its buffers.
- `list_channels()`, `get_channel(channel_id)`: metadata for the REST routes.
- `attach(channel_id) -> OpenChannel`: marks the single peer. A second attach raises,
  and the route turns that into a refusal.

### 5. Routes: one path, REST and websocket

Every route lives under the existing `/api/ws` router in `websockets_api.py`. Starlette
dispatches by scope type, so a GET route and a websocket route share a path without
conflict.

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/api/ws/channels` | List every open channel with its metadata. An inspection view, like `lsof`: it shows what is open, stuck or leaking, never what a channel means. |
| `GET` | `/api/ws/channels/{channel_id}` | One channel's metadata. 404 if not registered. |
| `WS` | `/api/ws/channels/{channel_id}` | Attach as the channel's peer. |

Channel metadata: `channel_id`, `direction`, `content_type`, `capacity`, `delivery`,
`data`, whether it is closed, whether a peer is attached, and bytes buffered per
direction.

The websocket uses the same single-use ticket handshake as `/events`
(`authenticate_websocket_connection`). Ticket issuance (`POST /api/ws/ticket`) admits an
operator holding either `USE_EVENTS_WEBSOCKET` or `USE_CHANNELS_WEBSOCKET`; there is no
separate permission for redeeming a ticket. A ticket is not bound to a route, so each
websocket route checks its own permission again at the handshake.

Wire protocol, one channel per socket:

- **Data.** Binary frames only, one per message, nothing else on the wire. The client
  learns the content type from `GET /api/ws/channels/{channel_id}` or from the domain
  that handed it the id.
- **Sending to the client.** The handler loops `await channel.get()` -> `send_bytes`.
- **Receiving from the client.** The handler loops `receive_bytes` ->
  `await channel.put()`. A full buffer stops the read loop, so back pressure reaches the
  client through TCP. A text frame from the client is refused with `1003`.
- **Signalling.** Done only with close codes:

| Situation | Code |
|---|---|
| Authentication or permission failure, operator revoked | `1008` (as the events socket) |
| End of stream (sender closed and buffer drained) | `1000` |
| Client closing an INPUT channel | `1000` from the client |
| Server shutting down, or client detaching | `1001` |
| Client sent a text frame | `1003` |
| Server error | `1011` |
| Channel not registered | `4404` |
| A peer is already attached | `4409` |
| Channel disposed while attached | `4410` |

The 4xxx codes follow the 4000 + HTTP status convention (as graphql-ws does).

A slow client means a slow socket, which fills the buffer, which blocks the producer. That
is the existing blocking behaviour, and nothing extra has to coordinate it.

### 6. How producers use it

**Capabilities.** A capability still declares a class-level set of `ChannelSpec`s.
`BaseAgentCapability.__init__` opens one channel per spec through
`self.services.channels_service.open(...)`, which is available because `construct_bound`
binds `_services` before `__init__` runs. No constructor parameter is added and
`agent_objects.py` stays unaware of specs: it reads `running_agent_capability.channels`
for the runtime as it does today. Inside the capability nothing changes:
`await self.channels["stdout"].put(b"...")`.

The capability closes its OUTPUT channels when it finishes. The task runtime disposes
them when the task is deleted or its agent removed, through `ChannelsService.dispose`,
replacing `TasksService._shutdown_buffers`. `TasksService` takes `ChannelsService` as a
constructor dependency.

The task carries the meaning: the task response and task metadata include
`{name: {channel_id, direction, content_type}}`, so `tasks attach <task_id>` has all it
needs.

**Plugins and other extensions.** `self.services.channels_service.open(spec=..., data=...)`
through `ExtensionServices`. The plugin's own API contract tells clients which channel id
means what, for example a chat plugin's room route returning that room's channel ids.
Disposing a plugin's channels on unload is phase 6.

**Trust boundary.** Only server-side code opens channels. A remote agent never gets a
channel. Its capability translates between task messages and channel messages, so the
listener and protocol limits still constrain everything the agent sends.

**Input is not validated.** The server never decodes, so a consumer of an INPUT channel
validates what it receives even when a content type is declared. The content type
describes the data; it does not guarantee it.

### 7. Authorization

One flat role permission, `USE_CHANNELS_WEBSOCKET` (named in parallel with
`USE_EVENTS_WEBSOCKET`), checked on the GET routes and at the websocket handshake. There
is no per-channel check: any operator holding the permission may attach to any open
channel, and `data` is never an authorization input. The permission is seeded into every
default role except the spectator role: it joins `_OPERATOR_PERMISSIONS` in
`consortium/server/objects/role_objects.py`, and the admin role already holds every
permission. When an operator is revoked, their
live channel sockets close with `1008`, the same session-lifecycle rule the events socket
follows.

### 8. Hazards documented, not prevented

- **Undrained RELIABLE channels block the sender at capacity.** Documented on
  `ChannelsService.open` and `ChannelSpec`. A blocked capability also stops reading its
  task inbox, so agent messages back up behind it.
- **Reliable means while attached.** A message sent just before a socket drops may be
  lost in flight. Resuming without loss needs offsets (phase 4, carried in the URL, not
  in frames).
- **No history for late readers** beyond what is still buffered.
- **Bidirectional channels cannot half-close** (section 3).
- **Stale ids.** A disposed channel's id in old domain metadata returns `4404`.
- **Memory grows with channels times capacity.** Capacity is the opener's choice.

### 9. Content types become a specified registry

`content_type` becomes a MIME type from a framework-defined registry. Each entry has a
written spec of what one message holds and the reference presentation.

| Content type | One message holds | Reference presentation |
|---|---|---|
| `text/plain; charset=utf-8` | a chunk of text (messages concatenate) | appending text pane |
| `application/vnd.consortium.terminal` | a chunk of ANSI/VT output (concatenates) | terminal emulator (xterm.js on web, passthrough in CLI) |
| `application/json` | one JSON value | live table, columns from keys |
| `application/vnd.consortium.progress+json` | one `{current, total, label}` record | progress bar (latest record wins) |
| `image/*`, `application/pdf` | one complete object | preview / download |
| `application/octet-stream` | opaque bytes | hex view plus save to file |

### 10. Typed writers

Raw `put(bytes)` lets a producer declare JSON and write something else. Typed writers,
chosen by content type, wrap the channel:

```python
await self.channels["results"].write({"pid": 4, "name": "lsass.exe"})  # one JSON value
await self.channels["stdout"].write("hello\n")  # UTF-8 text
await self.channels["progress"].write(current=40, total=100)  # progress record
```

The codec registry lives in the framework. `put(bytes)` stays available for
`octet-stream` and vendor types.

### 11. Client decoding pipeline

```
message -> decoder -> parser -> view model -> renderer
```

- **Concatenating types.** Text and terminal messages may split a UTF-8 code point or an
  escape sequence across messages, so their decoders carry partial state forward.
- **Renderer selection.** Exact MIME match, then `type/*`, then sniffing (only for
  `octet-stream` or unknown types), then hex. A declared type always wins.
- **Bounded client memory.** Capped scrollback and virtualised rows.
- **Extension renderers.** Extensions may register `application/vnd.<extension>.*` with a
  client renderer. Unknown types fall back to text or hex rather than failing.

### 12. Later: fan-out, replay and delivery modes

When several readers per channel become a real need (several operators watching one
shell), a per-channel broadcaster owned by `OpenChannel` replaces the handler's direct
`get()` loop:

- **Delivery modes** on `ChannelSpec`, beside `RELIABLE`: **LATEST** (keep only the last
  message; a late reader gets it at once, suiting progress and state) and
  **DROP_OLDEST** (telemetry, media).
- A **replay window** of the last N messages for late readers, with an offset query
  parameter on the websocket for resuming without loss.
- **Several writers.** With many senders a single writer closing should not end the
  stream (Go's advice is not to close from a sender when there are many). Whether a
  client may close then becomes a spec property.
- **Terminal replay caveat.** Replaying from the middle of a stream can start inside an
  escape sequence. Replay from a safe boundary, or emit reset-and-redraw checkpoints.
- `TaskRuntime.is_exhausted()` then accounts for channels that outlive their capability.

### 13. Later: channel groups

`ChannelSpec` gains an optional `group`. For example, `stdin`, `stdout` and `stderr` in
group `"shell"` render as one terminal. One socket per channel loses the ordering between
stdout and stderr and has no place to carry terminal controls (resize, signals), so groups
get an optional multiplexed socket: `WS /api/ws/channel-groups/{group_id}` with its own
framing and control frames. It sits on top of the per-channel primitive without changing
it, and the per-channel socket stays raw.

## Phasing

1. `ChannelSpec` / `OpenChannel` in `framework/channels/`, message-based buffers,
   `ChannelsService` (`open`, `close`, `dispose`, `attach`, list and get), the
   `/api/ws/channels` GET and websocket routes with the close codes above,
   `USE_CHANNELS_WEBSOCKET` and ticket issuance. Capabilities open their channels through
   `self.services`; tasks publish their channel map; task deletion and agent removal
   dispose. `RELIABLE` only, one peer per channel, all three directions.
2. CLI: `channels list`, `channels attach <channel_id>`, `tasks attach <task_id>`.
   Plain-text rendering, hex or save-to-file fallback.
3. Content type registry and typed writers.
4. Broadcaster, replay window and offsets, `LATEST` and `DROP_OLDEST`, several writers,
   `is_exhausted()` change.
5. Channel groups, multiplexed group socket, terminal control frames.
6. Plugin support: disposing a plugin's channels on unload.
7. Extension-registered renderers.

## Open questions

- Replay window size: per channel, per content type, or global?
- How do terminal checkpoints work when the producer, not the server, owns the terminal
  state?
