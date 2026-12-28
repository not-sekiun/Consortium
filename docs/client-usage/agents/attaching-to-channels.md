# Attaching to Channels

A channel is a typed message queue between server-side code (such as a running capability)
and one attached client, carrying output, input, or both. From the client, you can list
open channels, attach to a single channel by ID, or attach to all channels opened by a
task.

Channel commands require the `USE_CHANNELS_WEBSOCKET` permission (see
[Roles and Permissions](../../server-usage/roles-and-permissions.md)).

| Command | Description |
|---|---|
| `channel list` | List all open channels with their direction, content type, and state. Pass `-f`/`--full-id` to show full UUIDs |
| `channel attach <channel_id>` | Attach to a single channel. Pass `-s`/`--save <path>` to append raw output to a file instead of printing it |
| `task attach <task_id>` | Attach to all channels of a task |

`channel` is available in every connected interpreter. `task attach` is a sub-command of
`task`, available in the **Agents** and **Interact Agent** interpreters.

## Interactive sessions

Outbound messages are rendered as they arrive according to the channel's `content_type`:

- **`TEXT`**: printed line by line once each line is complete, with control characters
  escaped (such as `\x1b`).
- **`JSON`**: printed one JSON value per line, with control characters escaped.
- **`BINARY`**: printed as a hex dump.
- **`TERMINAL`**: written directly to your terminal without escaping so ANSI colors and
  cursor control sequences work normally.

Passing `--save <path>` to `channel attach <channel_id>` appends the raw incoming messages
to `<path>` instead of printing them.

This recording attaches to a channel that runs each line in a shell, and detaches with
`Ctrl-C`:

<div
  data-asciinema-cast="demos/channels_demo.cast"
  data-poster="npt:12"
></div>

### Keyboard controls

When none of the attached channels accepts input, press `Ctrl-C` or `Ctrl-D` to detach.

When an attached channel accepts `TEXT` (line-oriented) input, each entered line is sent
as a single message ending in `\n`:

| Key | Behavior |
|---|---|
| `Ctrl-D` | Closes the channel's input stream. Continues displaying remaining output, or detaches if there is no output channel |
| `Ctrl-C` | Detaches and leaves the channel open so another client can attach |

When an attached input channel has content type `TERMINAL`, the client hides its prompt
and sends each keypress immediately in raw mode. `Ctrl-C` and `Ctrl-D` are forwarded to
the remote program, and typed characters appear only if the remote program echoes them:

| Key | Behavior |
|---|---|
| `Ctrl-]` | Detaches and leaves the channel open so another client can attach |

An attach session also exits automatically once all attached channels close. Only one
client can attach to a channel at a time; attaching to an already-attached channel is
refused.

## Attaching to a task

When you task an agent and the capability opens channels, the client prints them along
with the attach command:

```text
[*] Opened channels: 'stdin' (INPUT), 'stdout' (OUTPUT). Attach to them with: task attach <task_id>
```

```text
task attach <task_id>
task attach <task_id> --input stdin
```

`task attach` attaches to every outbound channel opened by the task. When a task has
multiple outbound channels, each line is prefixed with the channel's name:

```text
[stdout] listening on 0.0.0.0:8080
[stderr] warning: certificate is self-signed
```

Typed input is sent to the task's inbound channel. If a task opens multiple channels that
accept input, pass `--input <name>` to select one; the other input channels remain
unattached.

Each attached channel consumes one WebSocket ticket, and ticket issuance is rate-limited
to 20 requests per minute. Attaching to a task with three channels therefore uses three
tickets.

Output buffered by a finished task remains readable until the task is deleted, its agent
is removed, or the server stops. Once all output has been read and the client detaches,
the channel is disposed. Input channels close as soon as the capability finishes.
