# Channel client-side interpretation: preliminary design

Status: **preliminary, backlog**. Nothing here is scheduled. Written 2026-12-15 against
`feature/bounded-buffer` at `62fc5069`.

## Goal

A client attached to a task should present each channel correctly, live, with no
per-capability client code. The server stays content-agnostic: it never decodes channel
bytes. Correct presentation comes from three things agreeing:

1. the capability **declares** what its bytes are,
2. a shared **codec** guarantees it writes exactly that, and
3. the client **selects a renderer** from the declaration.

## Where channels stand today

What `feature/bounded-buffer` provides:

- `Channel(name, direction, content_type="text/plain")` declared as a class-level set on a
  capability (`consortium/framework/agents/channels.py`), validated and turned into a
  name-keyed dict in `BaseAgentCapability.__init_subclass__`, published under `"channels"`
  in capability metadata.
- One `ChannelBuffer` per declared channel per task, created in
  `BaseAgentCapability.__init__` (`self.channels: dict[str, ChannelBuffer]`), shared by
  reference with `TaskRuntime.channels`.
- `ChannelBuffer` (`_channel_buffer.py`) is a `MemoryBoundedBuffer[bytes]`: exact
  `sys.getsizeof` accounting, copies `bytearray` on `put`, capped at
  `CHANNEL_BUFFER_MEMORY_LIMIT` (2 MiB), blocks the producer when full (RELIABLE only).
- Graceful shutdown (`immediate=False`) at capability teardown; immediate shutdown on
  task deletion or agent removal via `TaskRuntime.detach()` and
  `TasksService._shutdown_buffers`.

What it does not provide:

- No consumer. Nothing outside the capability reads `runtime.channels`: no API route, no
  websocket, no agent-side pump.
- An OUTPUT channel with no reader fills to 2 MiB and then blocks the capability.
- Single-consumer FIFO: a second reader would steal chunks, a late reader misses history.
- `TaskRuntime.is_exhausted()` ignores channels (comment says revisit once a client can
  outlive the capability).
- `content_type` is a free-form hint with no defined semantics or framing.

## Design

### 1. Content types become a specified registry

`content_type` becomes a real MIME type drawn from a framework-defined registry. Each
entry has a written spec: framing, encoding, and the reference presentation.

| Content type | Framing | Reference presentation |
|---|---|---|
| `text/plain; charset=utf-8` | stream | appending text pane |
| `application/vnd.consortium.terminal` | stream, ANSI/VT sequences | terminal emulator (xterm.js on web, passthrough in CLI) |
| `application/x-ndjson` | one JSON value per `\n` | live table, columns from keys |
| `application/vnd.consortium.progress+json` | NDJSON of `{current, total, label}` | progress bar (latest record wins) |
| `image/*`, `application/pdf` | single object, complete at end of stream | preview / download |
| `application/octet-stream` | stream | hex view plus save to file |

Open question: whether framing should be a separate declared field or always implied by
the content type. Preference: implied, so a declaration cannot contradict itself.

### 2. Typed writers on the capability side

Raw `put(bytes)` lets a capability declare NDJSON and write half a line. Each channel on
the capability instance is wrapped in a writer chosen by its content type:

```python
await self.channels["results"].write(
    {"pid": 4, "name": "lsass.exe"}
)  # NDJSON: encode + newline
await self.channels["stdout"].write("hello\n")  # text: UTF-8 encode
await self.channels["progress"].write(current=40, total=100)  # progress record
```

- The codec registry lives in the framework. Python encoders ship with it; each client
  language implements decoders against the same spec.
- An escape hatch (`write_bytes`) stays available for `octet-stream` and vendor types.
- This is the main guarantee: a client can only render reliably what the server
  promises is well formed.

### 3. Channel groups for composite views

`Channel` gains an optional `group`. Example: `stdin` (INPUT) with `stdout` and `stderr`
(OUTPUT) in group `"shell"` render as one interactive terminal: keystrokes to stdin, stderr
interleaved and tinted. Ungrouped channels render as independent panes.

Composite renderers may need control messages (terminal resize, signals). These travel as
typed control frames (see 5), never mixed into channel bytes.

### 4. Client decoding pipeline

Per channel:

```
bytes -> incremental decoder -> framer -> parser -> view model -> renderer
```

- **Incremental decoding.** Chunk boundaries are arbitrary. A UTF-8 code point or an
  ANSI escape can straddle two chunks; decoders must carry partial state forward (never
  `chunk.decode()` per chunk).
- **Framing per spec.** NDJSON holds back a partial trailing line until its newline.
- **Renderer selection.** Exact MIME match, then `type/*`, then sniffing, then hex.
  Sniffing (magic bytes, UTF-8 validity, presence of ANSI escapes, JSON-per-line) applies
  only when the declared type is `octet-stream` or unknown. A declared type always wins.
- **Bounded client memory.** Renderers append incrementally with capped scrollback and
  virtualised rows, so a long-running channel does not grow the client without bound.
- **Extension renderers.** Extensions may register vendor types
  (`application/vnd.<extension>.*`) along with a client renderer. Unknown types degrade to
  text or hex rather than failing.

### 5. Wire protocol: a task channels websocket

One websocket per task, authenticated with the existing websocket ticket mechanism.

1. **Attach.** Server sends a text frame with the channel declarations (name, direction,
   content type, group) so the client builds its layout before any data arrives.
2. **Data.** Binary frames: `[channel id varint][bytes]`. Channel ids are assigned in the
   attach frame.
3. **Control.** Text frames: per-channel end of stream, attach/detach, resize, errors.
4. **Input.** INPUT channels use the same binary frame layout in the client to server
   direction.

### 6. Fan-out, late attach and delivery policy

`ChannelBuffer` is single-consumer. Seamless viewing needs:

- A server-side **pump** per OUTPUT channel draining the buffer into a per-task
  **broadcaster**.
- The broadcaster keeps a **replay window** (ring buffer of the last N bytes) and fans out
  to every attached client.
- The planned **`delivery`** declaration chooses the policy:
  - **RELIABLE**: block the capability until the slowest reader grants credit.
  - **DROP_OLDEST**: for telemetry and progress where only the latest state matters.
  - **WINDOWED**: for terminals; late joiners get scrollback.
- Content types may suggest a default policy (progress to DROP_OLDEST, terminal to
  WINDOWED).
- **Terminal replay caveat.** A mid-stream byte replay can start inside an escape sequence.
  Either replay from a known safe boundary, or have the server emit periodic
  reset-and-redraw checkpoints.
- Once clients can attach, `TaskRuntime.is_exhausted()` must account for channel readers.

## Suggested phasing

1. Content type registry with specs, plus typed writers. Cheap; fixes the contract.
2. Task channels websocket, broadcaster with replay window, `delivery` policy, and the
   `is_exhausted` change.
3. Reference renderers in the Python client and CLI: text, terminal passthrough, NDJSON
   table, progress, hex.
4. Channel groups and terminal control frames.
5. Extension-registered renderers.

## Open questions

- Framing as an explicit field or always implied by content type?
- Who owns the broadcaster: `TaskRuntime`, or a dedicated channels service?
- Replay window size: per channel, per content type, or global?
- Does INPUT need back pressure towards the client (credit frames), or is the 2 MiB cap
  plus blocking the websocket reader enough?
- Do channels ever reach the agent (agent-side pump), or are they strictly
  capability-to-client?
- How do terminal checkpoints work when the capability, not the server, owns the terminal
  state?
