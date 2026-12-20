# Channels: framework primitive, transport and client interpretation

Status: **preliminary**. Revised 2026-12-21 on `feature/capability-channels`, after a
design review. Supersedes the 2026-12-15 draft, which scoped channels to a task and put
every channel of a task on one multiplexed websocket, and the 2026-12-20 revision, which
carried a `source` owner tag, raw byte streams and channel lifecycle events.

## Goal

A channel is a typed message queue between server-side code and an attached client, in
the spirit of a Go channel. It advertises everything about its content and nothing about
its domain:

- **what** travels on it: the content type of each message,
- **which way**: send, receive, or both,
- **how**: delivery semantics and capacity,
- **its state**: per direction, whether a peer is attached, how much is buffered.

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
  in capability metadata (but not yet in the capability wire model).
- One `ChannelBuffer` per declared channel per task, created in
  `BaseAgentCapability.__init__` (`self.channels: dict[str, ChannelBuffer]`), shared by
  reference with `TaskRuntime.channels`.
- `ChannelBuffer` is a `MemoryBoundedBuffer[bytes]` capped at
  `CHANNEL_BUFFER_MEMORY_LIMIT` (2 MiB) that blocks the producer when full. It charges
  Python object size, and like every `MemoryBoundedBuffer` it admits an oversized entry
  into an empty buffer.
- Graceful shutdown at capability teardown; immediate shutdown on task deletion or agent
  removal via `TaskRuntime.detach()` and `TasksService._shutdown_buffers`.

What it does not provide: any consumer. Nothing outside the capability reads or writes a
buffer, so an OUTPUT channel blocks its capability at 2 MiB and an INPUT channel never
receives anything. It also leaks: `TaskRuntime.is_exhausted()` ignores channels, so a
finished task's runtime, and with it the only reference to its channels, is dropped.

## Design

### 1. Channels carry messages

Each `put` is one message and is delivered as one websocket binary *message* (Uvicorn
reassembles fragmented frames before delivery). Websocket preserves message boundaries,
so the client receives exactly the messages the producer wrote. This is what makes
delivery modes meaningful (a "latest" or "drop oldest" policy needs elements to keep or
drop) and removes the need for in-band framing: a JSON channel carries one JSON value per
message, a video channel one frame per message, and a text channel's client simply
concatenates.

**Capacity** is counted in message bytes: a message costs `max(len(message), 1)`, so an
empty message is valid but not free. A message larger than the capacity can never fit:
a server-side `put` of one raises `ChannelMessageTooLargeError`, and a client message of
one closes the socket with `1009`. Channels check this before reaching the buffer, so the
`MemoryBoundedBuffer` empty-buffer exception stays as it is for task queues. Capacity must
be a positive integer.

### 2. Declaration and open channel are separate things

- **`ChannelSpec`** (today's `Channel`, renamed, no alias): an inert, hashable
  description.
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
  spec, its `data`, one `ChannelBuffer` per direction it carries, the state of each
  direction (section 3), whether it is disposed and whether a peer is attached. It is the
  **server-side end**:
  - `put(message)` sends to the client. Allowed on OUTPUT and BIDIRECTIONAL.
  - `get()` receives from the client. Allowed on INPUT and BIDIRECTIONAL. Returns
    `END_OF_STREAM` once the client has closed and everything is drained.
  - `close()` ends the server's sending direction. A no-op once disposed or already
    closed.
- **`ChannelPeer`**: the **client-side end**, returned by `ChannelsService.attach` and
  used only by the websocket handler. It mirrors `OpenChannel`: `receive()` takes the next
  message the server sent, `send(message)` delivers a client message, `close_inbound()`
  ends the client's sending direction, and `detach()` releases the attachment. Splitting
  the two ends, like Go's send-only and receive-only channel views, keeps server code from
  reading its own output.
- **`data`**: a free-form `dict[str, JsonValue]` set by the opener, like an agent's
  `agent_data`. It is a grab bag for diagnostics and for extensions that want to attach
  their own metadata. The framework never interprets it, never filters on it and never
  consults it for authorization. Where the framework itself has metadata worth
  publishing, it adds typed fields to `OpenChannel` instead of keys in `data`.
- All of these move out of `framework/agents/` into `consortium/framework/channels/`,
  because nothing about them is agent specific. The old `Channel` export is removed.

### 3. State: per direction, plus dispose

Each direction a channel carries has its own state. Only the **sender** of a direction
ends it, as in Go.

**Outbound** (server to client):

| State | Entered by | Effect |
|---|---|---|
| open | `open` | server may `put` |
| closed | server `close()` | no more `put`; the peer drains what is buffered |
| drained | closed and buffer empty | the attached socket is closed with `1000` |

**Inbound** (client to server):

| State | Entered by | Effect |
|---|---|---|
| open | `open` | the peer may `send` |
| closed | client closes its socket with `1000` | no more `send`; server `get` drains, then `END_OF_STREAM` |
| receiver gone | the server-side reader stops (a capability finishing) | buffered input is discarded and further client messages close the socket with `4410` |

**Dispose** applies to the whole channel and is terminal: it removes the channel from the
registry, marks it disposed, wakes the attached connection and discards anything
buffered. Only the opener disposes.

Rules that follow:

- A socket ends when **one** side ends its direction. The close code says whose
  direction ended: `1000` from the server means outbound is drained, `1000` from the
  client means inbound is closed. The other direction is unaffected and can be continued
  by attaching again. Any other client disconnect (`1001`, abnormal) only detaches.
- On an OUTPUT-only channel a client `1000` is just a detach: the client is not a sender
  there, so it has nothing to close.
- A websocket cannot half-close, so on a BIDIRECTIONAL channel continuing the other
  direction means attaching again. An extension that needs real half-close coordinates
  it in-band through its own protocol. The framework documents this and does not solve
  it. The framework's own declared channels are one-way.
- Attaching to a channel with nothing left to do (every direction it carries is drained,
  closed or receiver gone) is accepted and closed with `1000` at once.
- Disposal dominates: a disposed channel's `close()` is a no-op, and a connection woken
  by disposal closes with `4410` even if it was also at end of stream.
- A websocket handler never closes or disposes a channel on its own account.

### 4. `ChannelsService`

Owns the open channels in a dict keyed by `channel_id`. The websocket route receives only
an id, so an id-to-channel lookup is the mechanism itself, not extra machinery. It
publishes no events: the domain that opened a channel announces it through its own
events and metadata. Every method below is synchronous: each is a dict operation plus
flag changes with no `await`, so it is atomic on the event loop and callable from
synchronous code such as agent removal and task done callbacks.

- `open(spec, data) -> OpenChannel`: registers the channel.
- `dispose(channel_id)`: unregisters, marks disposed and sets the channel's disposed
  event before returning, then schedules the immediate shutdown of its buffers (which is
  async) with `run_async_background_task`, waking any server-side waiter with
  `END_OF_STREAM`. Disposing an id that is not registered raises
  `ChannelNotFoundError`.
- `attach(channel_id) -> ChannelPeer`: raises `ChannelNotFoundError` if not registered
  and `ChannelAlreadyAttachedError` if a peer is attached; otherwise marks the
  attachment. A rejected attach never touches the existing one.
- `list_channels()`, `get_channel(channel_id)`: metadata for the REST routes.

The service is wired once and shared: it lives in `ServerServices`, is the same instance
in `ExtensionServices` (as `channels_service`), and is a constructor dependency of
`TasksService` and whatever builds the capability (section 6).

### 5. Routes and the websocket handler

Every route lives under the existing `/api/ws` router in `websockets_api.py`. Starlette
dispatches by scope type, so a GET route and a websocket route share a path without
conflict.

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/api/ws/channels` | List every open channel with its metadata. An inspection view, like `lsof`: it shows what is open, stuck or leaking, never what a channel means. |
| `GET` | `/api/ws/channels/{channel_id}` | One channel's metadata. 404 if not registered. |
| `WS` | `/api/ws/channels/{channel_id}` | Attach as the channel's peer. |

Channel metadata: `channel_id`, `direction`, `content_type`, `capacity`, `delivery`,
`data`, the state of each direction, whether a peer is attached, and bytes buffered per
direction.

**Tickets.** The websocket uses the same single-use ticket handshake as `/events`
(`authenticate_websocket_connection`). `POST /api/ws/ticket` admits an operator holding
either `USE_EVENTS_WEBSOCKET` or `USE_CHANNELS_WEBSOCKET`. `AuthorizeUserRequest` checks
one permission and stacking two would require both, so the route gets an explicit
either-permission check. There is no separate permission for redeeming a ticket; each
websocket route checks its own permission again at the handshake. The ticket route's
existing 20-per-minute limit stays; `tasks attach` on a task with three channels spends
three tickets, which is documented.

**Handshake.**

1. Authentication and the permission check run before `accept()`, as for `/events`. A
   rejection there reaches the client as **HTTP 403**, not a close code.
2. `accept()`, then re-check authorization (a revocation during the handshake closes
   with `1008`), then `ChannelsService.attach`. Not registered closes with `4404`; a peer
   already attached closes with `4409`. These are sent after `accept()` so the client
   sees the code.
3. Everything after a successful attach runs in `try`/`finally: peer.detach()`.

**Serving.** Like the events handler, an `asyncio.TaskGroup` runs the connection's tasks,
and the connection task alone closes the socket:

- **Read loop** (always, so disconnects are seen): `websocket.receive()` and inspect the
  message type explicitly, since `receive_bytes()` raises `KeyError` on text.
  - a disconnect ends the connection; a client `1000` on a channel with inbound first
    calls `peer.close_inbound()`;
  - a text message closes with `1003`; a binary message on an OUTPUT-only channel closes
    with `1003`;
  - a binary message larger than capacity closes with `1009`;
  - a binary message while inbound is "receiver gone" closes with `4410`;
  - otherwise re-check authorization, then `await peer.send(message)`. A full buffer stops
    the read loop, so back pressure reaches the client through TCP.
- **Write loop** (if the channel has outbound): wait until a message is available,
  re-check authorization, and only then take it with `peer.receive()` and `send_bytes`.
  Checking before taking means a revoked reader never consumes a message another reader
  would have received. At outbound drained, close with `1000`.
- **Disposal watcher**: awaits the channel's disposed event and closes with `4410`.

Whichever finishes first ends the group and cancels the rest; cancellation is never
swallowed.

**Close codes.**

| Situation | Code |
|---|---|
| Handshake authentication or permission failure | HTTP 403 (before accept) |
| Operator revoked after accept | `1008` (as the events socket) |
| Outbound drained (server direction ended) | `1000` from the server |
| Inbound closed (client direction ended) | `1000` from the client |
| Client detaching | `1001` from the client |
| Server shutting down | `1012` (what Uvicorn sends) |
| Client sent text, or binary on an OUTPUT-only channel | `1003` |
| Client message larger than capacity | `1009` |
| Server error | `1011` |
| Channel not registered | `4404` |
| A peer is already attached | `4409` |
| Channel disposed, client writing after the receiver is gone or after its direction was already ended | `4410` |

The 4xxx codes follow the 4000 + HTTP status convention (as graphql-ws does).

A slow client means a slow socket, which fills the buffer, which blocks the producer.
That is the existing blocking behaviour, and nothing extra has to coordinate it.

### 6. How producers use it

**Capabilities.** A capability still declares a class-level set of `ChannelSpec`s. The
server opens and owns them:

1. In the task creation sequence in `agent_objects.py` (the uninterrupted block the
   comment at ~line 406 protects), the server opens one channel per declared spec through
   `ChannelsService.open`, reading the specs off the capability class before it is
   constructed.
2. It constructs the capability with `construct_bound`, passing the opened channels as a
   `_channels` binding next to `_services`. No constructor parameter is added, and
   `self.channels` inside the capability maps name to `OpenChannel` as before:
   `await self.channels["stdout"].put(b"...")`. `BaseAgentCapability.__init__` no longer
   creates buffers.
3. If construction raises, including in a subclass after `super().__init__()`, the
   server disposes every channel it opened before re-raising, so a failed task creation
   leaves nothing registered.
4. The task record stores a snapshot `{name: {channel_id, direction, content_type}}` before
   the task is published. It never holds live channel objects. The task response and task
   metadata carry it, so `tasks attach <task_id>` has all it needs.

The task record is the domain's handle on its channels, so disposal follows it:

- **Capability finishes** (the done callback in `agent_objects.py`): OUTPUT channels, and
  the outbound half of BIDIRECTIONAL ones, are closed and stay readable. INPUT channels
  are disposed. BIDIRECTIONAL inbound moves to "receiver gone".
- **Task deleted**: `TasksService.delete_task_by_task_id` disposes every channel id in the
  task record.
- **Agent removed**: `TasksService._error_pending_tasks_for_agent` disposes every channel
  id in the agent's task records.

`TaskRuntime` stops holding channels: `attach` loses its `channels` argument, `detach`
returns only the task queues, and `is_exhausted()` stays as it is, with its "channels
deliberately left out" comment removed. `_shutdown_buffers` keeps shutting the task
queues down; channel disposal is a separate step through `ChannelsService`. Capability
teardown still closes and cancels as it does today; with disposal dominating `close()`
(section 3), a teardown racing a deletion is harmless.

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

**Wire models.** The task model gains the channel map; the capability model in
`c2_type_models.py` gains the channel declarations (`name`, `direction`, `content_type`,
`capacity`, `delivery`), which `BaseAgentCapability` already serializes. After agent
removal the task records keep their maps, and their ids return `4404`.

### 7. Authorization

One flat role permission, `USE_CHANNELS_WEBSOCKET` (named in parallel with
`USE_EVENTS_WEBSOCKET`), checked on the GET routes and at the websocket handshake. There
is no per-channel check: any operator holding the permission may attach to any open
channel, and `data` is never an authorization input. The permission is seeded into every
default role except the spectator role: it joins `_OPERATOR_PERMISSIONS` in
`consortium/server/objects/role_objects.py`, and the admin role already holds every
permission.

Revocation follows the events socket: authorization is re-checked after accept, before
every message is taken for a client and before every client message is committed. A
revoked operator's socket closes with `1008`; an idle one closes at its next message.

### 8. Hazards documented, not prevented

- **Undrained RELIABLE channels block the sender at capacity.** Documented on
  `ChannelsService.open` and `ChannelSpec`. A blocked capability also stops reading its
  task inbox, so agent messages back up behind it.
- **A client blocked writing holds its attachment.** While a client message waits for
  space, the read loop cannot see a disconnect queued behind it, so the attachment is
  released only when the server-side reader makes space or the channel is disposed.
  This is the cost of real back pressure without an unbounded staging queue.
- **Reliable means while attached.** A message sent just before a socket drops may be
  lost in flight. Resuming without loss needs offsets (phase 4, carried in the URL, not
  in frames).
- **No history for late readers** beyond what is still buffered.
- **Bidirectional channels cannot half-close** on one socket (section 3).
- **Idle revoked sockets** stay open until their next message, as on the events socket.
- **Stale ids.** A disposed channel's id in old domain metadata returns `4404`.
- **Memory grows with channels times capacity.** Capacity is the opener's choice.
- **Tickets are rate limited** to 20 per minute per operator, one per channel attached.

### 8a. Server shutdown disposes every channel first

Uvicorn reads at most one message ahead of the app: after each complete message it
pauses reading the socket until the app calls `websocket.receive()`
(`websockets_sansio_impl.py`), which is what turns a full INPUT buffer into TCP back
pressure on the client. On shutdown Uvicorn delivers its `1012` disconnect through that
same receive queue and then waits for every connection task with no graceful timeout,
and the framework's own shutdown only runs after that wait. A read loop blocked in
`peer.send` never calls `receive()` again, so it would never see the disconnect, and
shutdown would hang.

So every registered channel is disposed **when shutdown begins, before Uvicorn waits on
connections**. Disposal wakes every handler through its disposal watcher, which closes
with `4410`. The hook lives in `AppService` at the point shutdown starts; it must be the
smallest direct mechanism available there, not a general registry of shutdown callbacks.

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
`receive()` loop:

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

### 13. Later: channel groups

`ChannelSpec` gains an optional `group`. For example, `stdin`, `stdout` and `stderr` in
group `"shell"` render as one terminal. One socket per channel loses the ordering between
stdout and stderr and has no place to carry terminal controls (resize, signals), so groups
get an optional multiplexed socket: `WS /api/ws/channel-groups/{group_id}` with its own
framing and control frames. It sits on top of the per-channel primitive without changing
it, and the per-channel socket stays raw.

## Phasing

1. Server side:
   - `ChannelSpec`, `OpenChannel`, `ChannelPeer` in `framework/channels/`; byte-length
     capacity with strict oversize rejection; per-direction state and dispose.
   - `ChannelsService` (`open`, `dispose`, `attach`, list, get), wired into
     `ServerServices`, `ExtensionServices` and `TasksService`.
   - The `/api/ws/channels` GET and websocket routes, the handshake, the handler and
     the close codes above.
   - `USE_CHANNELS_WEBSOCKET`, its seeding, and the either-permission ticket check.
   - Capability channels opened and bound by the server with rollback; the task channel
     map in the task record and wire model; channel declarations in the capability wire
     model; disposal on capability finish (INPUT), task deletion and agent removal;
     `TaskRuntime` no longer holding channels.
   - Disposing every channel when server shutdown begins (section 8a).
   - `RELIABLE` only, one peer per channel, all three directions.
2. CLI: `channels list`, `channels attach <channel_id>`, `tasks attach <task_id>`.
   Plain-text rendering, hex or save-to-file fallback.
3. Content type registry and typed writers.
4. Broadcaster, replay window and offsets, `LATEST` and `DROP_OLDEST`, several writers.
5. Channel groups, multiplexed group socket, terminal control frames.
6. Plugin support: disposing a plugin's channels on unload.
7. Extension-registered renderers.

## Phase 1 build order

The implementation order for phase 1, one commit per step. Each commit runs
`uv run pre-commit run --all-files` and `uv run pytest --tb=short` (pytest outside the
network sandbox) and must pass before committing. Commits are authored as `not-sekiun`
with the no-reply email, lowercase past-tense summaries, and no AI attribution. No
pushing. If the design is ambiguous or contradicts the code at any point, stop and raise
the question rather than choosing silently.

1. **Framework primitives** in `consortium/framework/channels/`: `ChannelSpec` (rename of
   `channels.py`'s `Channel`, no alias, old export removed), directions
   `OUTPUT`/`INPUT`/`BIDIRECTIONAL`, `delivery` `RELIABLE`, `capacity`; `OpenChannel`
   (server end: `put`/`get`/`close`) and `ChannelPeer` (client end:
   `receive`/`send`/`close_inbound`/`detach`); `ChannelBuffer` moved here with byte-length
   accounting `max(len, 1)` and strict oversize rejection
   (`ChannelMessageTooLargeError`), leaving `MemoryBoundedBuffer` and task-queue semantics
   unchanged; per-direction state and dispose per section 3. Framework tests.
2. **`ChannelsService`** (`open`, `dispose`, `attach`, `list_channels`, `get_channel`; all
   synchronous; `dispose` schedules the immediate buffer shutdown with
   `run_async_background_task`), wired as one shared instance into `ServerServices`,
   `ExtensionServices` (as `channels_service`) and `TasksService` (constructor
   dependency). Service exceptions per `layers-and-errors.md`. Tests.
3. **Capability integration** per section 6: `agent_objects` opens channels from the class
   specs inside the uninterrupted task-creation block, binds them as `_channels` via
   `construct_bound`, and disposes them if construction raises; `BaseAgentCapability`
   `__init__` stops creating buffers; the task record stores the
   `{name: {channel_id, direction, content_type}}` snapshot before publication; capability
   finish closes OUTPUT (and BIDIRECTIONAL outbound), disposes INPUT, sets BIDIRECTIONAL
   inbound to receiver gone; task deletion and agent removal dispose the task record's
   channel ids; `TaskRuntime` no longer holds channels (`attach` loses `channels`,
   `detach` returns only task queues, remove the "channels deliberately left out"
   comment); `_shutdown_buffers` keeps shutting task queues. Update existing capability
   channel tests to use a real channels service rather than unbound/mocked instances.
4. **Permission**: `USE_CHANNELS_WEBSOCKET` in `enums.py`, added to
   `_OPERATOR_PERMISSIONS` in `role_objects.py` (not spectator); `POST /api/ws/ticket`
   admits either `USE_EVENTS_WEBSOCKET` or `USE_CHANNELS_WEBSOCKET` through an explicit
   either-permission check (`AuthorizeUserRequest` checks one permission only). Tests.
5. **Routes and the websocket handler** per section 5 under the existing `/api/ws` router:
   the two GET routes and the WS route; handshake (403 before accept, then `1008`, `4404`,
   `4409` after accept, `try`/`finally` detach); an `asyncio.TaskGroup` of read loop, write
   loop (if outbound) and disposal watcher, mirroring `events_websocket_service.py`; every
   close code in the section 5 table; authorization re-checked before taking an outbound
   message and before committing an inbound one. Server shutdown disposes every channel
   when shutdown begins, before Uvicorn waits on connections (section 8a), via the smallest
   direct hook in `AppService` (stop and report if it would need new cross-cutting
   machinery). End-to-end API tests.
6. **Wire models**: the task model gains the channel map; the capability model in
   `c2_type_models.py` gains the channel declarations. Tests.
7. **Docs**: reference docs and docstrings for the new public surfaces, following
   `writing-documentation.md`.

## Phase 1 decisions

Settled while building phase 1, where the design above was silent or the build differed
from it. Each was reviewed and kept.

1. **Buffer location.** `MemoryBoundedBuffer` lives in `framework/_core/` to break a
   circular import. Task queue semantics are unchanged.
2. **Declaration errors.** The old channel exceptions are `ChannelSpec…` errors in
   `channels_framework_exceptions`, following the `Channel` to `ChannelSpec` rename. No
   aliases.
3. **Enums.** The channel enums live in `consortium/api/models/enums.py`, the only module
   API models may import from, and `framework.channels` re-exports them.
4. **`ChannelsService.find_channel`.** Returns the open channel or `None`, for cleanup
   paths that legitimately meet channels already disposed (INPUT channels on capability
   finish, agent removal before task deletion). `dispose` keeps raising
   `ChannelNotFoundError`.
5. **Wiring order.** `TasksService` takes its channels service in step 3, where it is first
   used, not step 2.
6. **Capability finish.** The capability's own teardown closes the channels it sends on;
   the server then disposes INPUT channels and sets BIDIRECTIONAL inbound to receiver
   gone. This happens before `AGENT_TASK_COMPLETED` handlers run, so a client is never
   left sending into a terminal task.
7. **Closed inbound.** A client sending on an inbound direction an earlier peer already
   ended gets `4410`, like a client sending after the receiver is gone.
8. **Reattaching to a drained BIDIRECTIONAL channel.** With the outbound direction
   drained, the server does not close at once and serves inbound only, so a client can
   attach again to continue sending. If the receiver then goes, the socket closes with
   `4410`.
9. **Python client.** `get_all_channels` and `get_channel_by_channel_id` are on the REST
   client, required by the route coverage test and used by phase 2.
10. **Private seam in API tests.** Two websocket tests call `OpenChannel._release_receiver()`
    directly, commented: the public path (a capability finishing) is covered at the
    capability layer.
11. **Commit attribution.** No AI attribution or session trailers, per `AGENTS.md`.
12. **Detached peers.** Every `ChannelPeer` operation started after `detach()` raises
    `ChannelPeerDetachedError`. An operation already waiting is not interrupted and
    completes as the detached peer's; `detach()` documents this rather than waking every
    waiter. The websocket handler detaches only once its tasks have stopped.
13. **Authorization at commit.** An inbound message waits for buffer space
    (`ChannelPeer.wait_sendable`) before authorization is re-checked, so a revocation while
    it waits withholds it. A connection no longer authorized only detaches when it closes,
    whatever its close code.

## Open questions

- Replay window size: per channel, per content type, or global?
- How do terminal checkpoints work when the producer, not the server, owns the terminal
  state?
