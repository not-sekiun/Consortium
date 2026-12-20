# Channels: framework primitive, transport and client interpretation

Status: **preliminary**. Revised 2026-12-20 on `feature/capability-channels`. Supersedes
the 2026-12-15 draft, which scoped channels to a task and put every channel of a task on
one multiplexed websocket.

## Goal

Channels are a generic framework primitive: a named, directional byte stream between
server-side code and an attached client. Any server-side producer can open one: a
capability for a running task, a plugin, a listener. Clients find and attach to every
channel the same way, whoever opened it. Capabilities are one user of the primitive and
get no special path.

The server stays content-agnostic and never decodes channel bytes. A client presents a
channel correctly because three things agree:

1. the producer **declares** what its bytes are,
2. a shared **codec** guarantees it writes exactly that, and
3. the client **selects a renderer** from the declaration.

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

### 1. Declaration and open channel are separate things

- **`ChannelSpec`** (today's `Channel`, renamed): an inert description with name,
  direction and content type. Capabilities still declare a class-level set of them.
- **`OpenChannel`**: a live channel. It holds a server-assigned `channel_id` (UUID), its
  spec, its `source`, a `ChannelBuffer` and whether a reader is attached. It exists from
  `open` to `close`.
- Both move out of `framework/agents/` into `consortium/framework/channels/`, because
  nothing about them is agent specific.

`source` records who opened the channel, e.g. `{"kind": "task", "task_id": ...}` or
`{"kind": "plugin", "plugin": ...}`. It is attribution for display and filtering only and
is never an authorization input (see Authorization Model in `AGENTS.md`).

### 2. `ChannelsService`

Owns the open channels in a dict keyed by `channel_id`. The websocket route receives only
an id, so an id-to-channel lookup is the mechanism itself, not extra machinery. It is a
plain dict with no callbacks.

- `open(spec, source) -> OpenChannel`: registers the channel and publishes
  `CHANNEL_OPENED`.
- `close(channel_id, immediate)`: shuts the buffer down (graceful lets a reader drain what
  is left; immediate discards it), removes the channel and publishes `CHANNEL_CLOSED`.
- `list_channels()`, `get_channel(channel_id)`: metadata for the REST routes.
- `attach(channel_id) -> OpenChannel`: marks the single reader. A second attach raises,
  and the route turns that into a refusal.

**The opener closes the channel.** The task runtime closes its task's channels when the
task ends or is deleted, replacing `TasksService._shutdown_buffers`. A plugin's channels
are closed when the plugin unloads. A websocket handler never closes a channel. It only
detaches, so a client disconnecting does not end the producer's stream.

### 3. Routes: one path, REST and websocket

Every route lives under the existing `/api/ws` router in `websockets_api.py`. Starlette
dispatches by scope type, so a GET route and a websocket route share a path without
conflict.

| Method | Path | Behaviour |
|---|---|---|
| `GET` | `/api/ws/channels` | List open channels with their metadata. May be filtered by `source` kind or id. |
| `GET` | `/api/ws/channels/{channel_id}` | One channel's metadata: id, name, direction, content type, source, whether a reader is attached. 404 if not open. |
| `WS` | `/api/ws/channels/{channel_id}` | Attach as the channel's reader (OUTPUT) or writer (INPUT). |

The websocket uses the same single-use ticket handshake as `/events`
(`authenticate_websocket_connection`). Ticket issuance (`POST /api/ws/ticket`) admits an
operator holding either `USE_EVENTS_WEBSOCKET` or `USE_CHANNELS_WEBSOCKET`; there is no
separate permission for redeeming a ticket. A ticket is not bound to a route, so each
websocket route checks its own permission again at the handshake.

Wire protocol, one channel per socket:

1. **Attach.** Server sends one text frame with the channel metadata (the same body as
   the GET), so the client picks a renderer before any data arrives.
2. **Data.** Binary frames carry raw bytes and nothing else. One socket carries one
   channel, so frames need no channel-id prefix.
3. **Control.** Text frames: end of stream, errors.
4. **OUTPUT.** The handler loops `await buffer.get()` -> `send_bytes`. On `END_OF_STREAM` it
   sends an end-of-stream control frame and closes the socket.
5. **INPUT.** The handler loops `receive_bytes` -> `await buffer.put()`. A full buffer stops
   the read loop, so back pressure reaches the client through TCP.
6. **Second reader.** Refused at the handshake with a dedicated close code, so the
   single-reader limit is an explicit rule rather than chunks silently going to whichever
   reader asks first.

A slow client means a slow socket, which fills the buffer, which blocks the producer. That
is the existing blocking behaviour, and nothing extra has to coordinate it.

### 4. How producers use it

**Capabilities.** At task start the framework opens one channel per declared spec with
`source={"kind": "task", "task_id": ...}`. Inside the capability nothing changes:
`await self.channels["stdout"].put(b"...")`. Task metadata gains a name -> `channel_id` map,
so `tasks attach <task_id>` resolves the ids and opens one socket per channel.

**Plugins.** `self.services.channels.open(spec=..., source=...)`, in line with the
extension services injection direction. They write to or read from the returned channel's
buffer directly.

**Trust boundary.** Only server-side code opens channels. A remote agent never gets a
channel. Its capability translates between task messages and channel bytes, so the
listener and protocol limits still constrain everything the agent sends.

### 5. Authorization

One flat role permission, `USE_CHANNELS_WEBSOCKET` (named in parallel with
`USE_EVENTS_WEBSOCKET`), checked on the GET routes and at the
websocket handshake. There is no per-channel or per-source check: any operator holding
the permission may attach to any open channel. When an operator is revoked, their live
channel sockets close, the same session-lifecycle rule the events socket follows.

### 6. Hazards documented, not prevented

- **Undrained OUTPUT blocks the producer at 2 MiB.** Documented on `ChannelsService.open`
  and `ChannelSpec`. A producer that wants "drop when nobody is watching" gets it from the
  later `delivery` option (section 10), not from a default every producer inherits.
- **No history for late readers.** A reader sees bytes from the moment it attaches, minus
  what an earlier reader already took.
- **No attach after close.** Once the opener closes a channel it is gone from the
  registry. A reader already attached keeps its reference and drains what is left.

### 7. Content types become a specified registry

`content_type` becomes a real MIME type from a framework-defined registry. Each entry has
a written spec: framing, encoding and the reference presentation.

| Content type | Framing | Reference presentation |
|---|---|---|
| `text/plain; charset=utf-8` | stream | appending text pane |
| `application/vnd.consortium.terminal` | stream, ANSI/VT sequences | terminal emulator (xterm.js on web, passthrough in CLI) |
| `application/x-ndjson` | one JSON value per `\n` | live table, columns from keys |
| `application/vnd.consortium.progress+json` | NDJSON of `{current, total, label}` | progress bar (latest record wins) |
| `image/*`, `application/pdf` | single object, complete at end of stream | preview / download |
| `application/octet-stream` | stream | hex view plus save to file |

Framing is implied by the content type, so a declaration cannot contradict itself.

### 8. Typed writers

Raw `put(bytes)` lets a producer declare NDJSON and then write half a line. Typed writers,
chosen by content type, wrap the buffer:

```python
await self.channels["results"].write({"pid": 4, "name": "lsass.exe"})  # NDJSON
await self.channels["stdout"].write("hello\n")  # UTF-8 text
await self.channels["progress"].write(current=40, total=100)  # progress record
```

The codec registry lives in the framework. `write_bytes` stays available for
`octet-stream` and vendor types.

### 9. Client decoding pipeline

```
bytes -> incremental decoder -> framer -> parser -> view model -> renderer
```

- **Incremental decoding.** Chunk boundaries are arbitrary. Decoders carry partial UTF-8
  code points and partial escape sequences forward to the next chunk.
- **Framing per spec.** NDJSON holds a partial trailing line back until its newline arrives.
- **Renderer selection.** Exact MIME match, then `type/*`, then sniffing (only for
  `octet-stream` or unknown types), then hex. A declared type always wins.
- **Bounded client memory.** Capped scrollback and virtualised rows.
- **Extension renderers.** Extensions may register `application/vnd.<extension>.*` with a
  client renderer. Unknown types fall back to text or hex rather than failing.

### 10. Later: fan-out, replay and delivery policy

When several readers per channel become a real need (several operators watching one
shell), a per-channel broadcaster owned by `OpenChannel` replaces the handler's direct
`get()` loop:

- A **replay window** (ring buffer of the last N bytes) for late readers.
- A **`delivery`** option on `ChannelSpec`, defaulting to today's blocking behaviour:
  **RELIABLE** (block until the slowest reader catches up), **DROP_OLDEST** (telemetry,
  progress), **WINDOWED** (terminals with scrollback).
- **Terminal replay caveat.** Replaying from the middle of a stream can start inside an
  escape sequence. Replay from a safe boundary, or emit reset-and-redraw checkpoints.
- `TaskRuntime.is_exhausted()` then accounts for channels that outlive their capability.

### 11. Later: channel groups

`ChannelSpec` gains an optional `group`. For example, `stdin`, `stdout` and `stderr` in
group `"shell"` render as one terminal. One socket per channel loses the ordering between
stdout and stderr and has no place to carry terminal controls (resize, signals), so groups
get an optional multiplexed socket: `WS /api/ws/channel-groups/{group_id}` with
`[channel id varint][bytes]` binary frames and typed control frames. It sits on top of the
per-channel primitive without changing it.

## Phasing

1. `ChannelSpec` / `OpenChannel` in `framework/channels/`, `ChannelsService`, the
   `/api/ws/channels` GET and websocket routes, the permission and events. Capabilities
   open their channels through the service. One reader per channel.
2. CLI: `channels list`, `channels attach <channel_id>`, `tasks attach <task_id>`.
   Plain-text rendering, hex or save-to-file fallback.
3. Content type registry and typed writers.
4. Broadcaster, replay window, `delivery` option, `is_exhausted()` change.
5. Channel groups, multiplexed group socket, terminal control frames.
6. Extension-registered renderers.

## Open questions

- Is `source` enough for discovery, or do producers need free-form labels as well?
- Should `GET /api/ws/channels` be filtered with query parameters, or should the task and
  plugin metadata routes carry their own channel ids and be the main way to find them?
- Replay window size: per channel, per content type, or global?
- How do terminal checkpoints work when the producer, not the server, owns the terminal
  state?
