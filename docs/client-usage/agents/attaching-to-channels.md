# Attaching to Channels

A channel is a message queue between code on the server and one attached client: a
capability's output stream, an input it reads, or both. The client can list open
channels, attach to one by its ID, or attach to every channel of a task at once.
Everything here requires the `USE_CHANNELS_WEBSOCKET` permission (see
[Roles and Permissions](../../server-usage/roles-and-permissions.md)).

| Command | Description |
|---|---|
| `channel list` | List every open channel with its direction, content type and state. `-f/--full-id` shows whole IDs |
| `channel attach <channel_id>` | Attach to one channel |
| `task attach <task_id>` | Attach to every channel of a task |

`channel` works in every connected interpreter. `task attach` is a sub-command of
`task`, in the Agents and Interact Agent interpreters.

## While attached

What a channel sends is printed as it arrives: `TEXT` channels as text, each line once it is
complete, `JSON` channels one value per line, and `BINARY` channels as hex. Control characters are
spelled out, such as `\x1b`. `channel attach <channel_id> --save <path>` appends the raw
messages to a file instead of printing them.

A channel of the content type `TERMINAL` holds the output of a terminal program. It is printed as is, so your terminal shows its colors and acts on its
other control sequences.

If none of the channels takes input, Ctrl-C or Ctrl-D detaches.

If the channel takes input, each line you enter is sent as one message, ending in a
newline:

| Key | Effect |
|---|---|
| Ctrl-D | Ends the channel's input. Goes on showing the task's other channels, or detaches if there are none |
| Ctrl-C | Detaches and leaves the channel open for the next peer |

If the channel that takes input is a `TERMINAL` one, there is no prompt, and every key is
sent as you press it. Ctrl-C and Ctrl-D go to the program too, and you see what you type only
if it answers with it:

| Key | Effect |
|---|---|
| Ctrl-] | Detaches and leaves the channel open for the next peer |

The session also ends by itself once every channel attached to has closed. A channel
has at most one peer at a time, so attaching to a channel someone else is attached to is
refused.

## Attaching to a task

When you task an agent and the capability opens channels, the client lists them with the
command to attach:

```text
[*] Opened channels: 'stdin' (INPUT), 'stdout' (OUTPUT). Attach to them with: task attach <task_id>
```

```text
task attach <task_id>
task attach <task_id> --input stdin
```

`task attach` attaches to every channel the task's capability sends on. If there are several,
it prefixes each line with the channel's name:

```text
[stdout] listening on 0.0.0.0:8080
[stderr] warning: certificate is self-signed
```

Lines you enter go to the task's channel that takes input. A task with several such
channels needs `--input <name>` to pick one; the others are left free.

Each channel attached to spends one websocket ticket, and tickets are limited to 20 per
minute, so attaching to a task with three channels spends three.

A finished task's output can still be read until the task is deleted, its agent is removed
or the server stops. Once you have read all of a channel and detached, the channel is gone.
The task's input channels close when its capability finishes.
