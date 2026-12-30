# Capability Channels

Channels let an operator exchange live data with a running capability: streaming output,
interactive input, or both. Common uses include interactive shells, live log streams, and
prompt-driven workflows.

A channel runs between the server-side capability and one attached operator. The agent
does not interact with channels directly: the capability continues communicating with the
agent via `send_to_agent()` and `recv_from_agent()` and forwards data between the agent
and its channels.

| Requirement | Mechanism |
|---|---|
| Final task result | Return `Success` or `Failure` |
| Persistent task timeline entry | `self.event_logger` |
| Ephemeral progress update | `self.event_logger.update_progress(...)` |
| Live output or interactive operator input | Channel (consumed messages are not persisted) |

## Declaring channels

Define `channels` on the capability class as a set of `ChannelSpec` instances. The
following capability forwards each line typed by the operator to the agent and writes the
agent's response to an output channel:

```python
from consortium.framework.agents import BaseAgentCapability, Success
from consortium.framework.channels import ChannelDirection, ChannelSpec


class EchoCapability(BaseAgentCapability):
    name = "echo"
    description = "Send each line you type to the agent and show its answer."
    authors = {"Your Name"}
    channels = {
        ChannelSpec(name="stdin", direction=ChannelDirection.INPUT),
        ChannelSpec(name="stdout", direction=ChannelDirection.OUTPUT),
    }

    async def on_execute(self) -> Success:
        stdin, stdout = self.channels["stdin"], self.channels["stdout"]
        async for line in stdin:
            await self.send_to_agent(data={"text": line.decode()})
            answer = await self.recv_from_agent()
            await stdout.put(answer.data["text"].encode())
        return Success(message="The operator ended the input.")
```

The server opens the declared channels for each task before `on_execute()` runs and
exposes them in `self.channels`, keyed by `name`. When an operator tasks the agent, the
client lists the opened channels and shows the `task attach <task_id>` command (see
[Attaching to Channels](../../../client-usage/agents/attaching-to-channels.md)).

| Parameter | Description |
|---|---|
| `name` | Key in `self.channels` and line prefix in the client when multiple output channels are attached. Must be unique within the capability |
| `direction` | `ChannelDirection.OUTPUT` (capability to operator), `ChannelDirection.INPUT` (operator to capability), or `ChannelDirection.BIDIRECTIONAL` |
| `content_type` | Payload format hint (see [Content types](#content-types)). Defaults to `ChannelContentType.TEXT` |
| `capacity` | Maximum buffered bytes per direction and maximum single-message size. Defaults to 2 MiB. Clients cannot send more than 16 MiB in a single frame regardless of `capacity` |
| `delivery` | What happens to output the operator has not read: `ChannelDelivery.RELIABLE` keeps all of it, `ChannelDelivery.LATEST` keeps only the last message (see [Live state](#live-state)). Defaults to `RELIABLE` |

Prefer separate `INPUT` and `OUTPUT` channels over a single `BIDIRECTIONAL` channel unless
input and output belong to the same stream, such as a terminal. Closing the outbound
direction of a `BIDIRECTIONAL` channel closes the operator's WebSocket connection,
requiring them to re-attach to continue sending input.

## Sending and receiving

| Operation | Description |
|---|---|
| `await channel.put(message)` | Sends `bytes` to the operator. Blocks while the outbound buffer is full, unless the channel is [`LATEST`](#live-state) |
| `async for message in channel` | Yields incoming `bytes` messages until the operator ends input and all buffered messages have been read |
| `await channel.get()` | Returns the next incoming `bytes` message, or `END_OF_STREAM` once input has ended and been drained (or the channel is disposed) |
| `await channel.close()` | Closes the outbound direction early. The server closes channels automatically when the capability finishes |

On `TEXT` input channels, the client sends each entered line as one message ending in
`\n`. On `TERMINAL` input channels, the client sends raw keystrokes as they are pressed
(see [Raw input](#raw-input)).

!!! warning "Blocking on unread output"
    An operator does not need to be attached before `put()` is called. Messages buffer up
    to `capacity`, after which `put()` blocks until an operator attaches and reads. Avoid
    writing to a channel if the task must complete without an attached operator, or guard
    `put()` calls with `asyncio.timeout`. While a capability is blocked it does not read
    from its agent either, which can end up blocking the agent. See
    [Streaming from the agent](#streaming-from-the-agent).

## Streaming from the agent

A capability that is blocked in `put()` stops reading what its agent sends. The server
holds only a limited amount of unread output for a task. After that the agent itself is
blocked, and one that shares a single connection between everything it sends, such as a
WebSocket agent, can lose that connection.

An agent that streams a lot to a `RELIABLE` channel should therefore wait for
acknowledgements. The capability acknowledges a message once the channel has accepted it:

```python
    async def on_execute(self) -> Success:
        stdout = self.channels["stdout"]
        while not (output := await self.recv_from_agent()).data.get("end"):
            await stdout.put(output.data["text"].encode())
            await self.send_to_agent(data={"type": "ack"})
        return Success(message="The stream ended.")
```

The agent sends a few messages ahead, then waits. In pseudocode:

```python
WINDOW = 8

unacknowledged = 0
for text in read_output():
    if unacknowledged == WINDOW:
        wait_for_input(task_id)  # Returns on the next {"type": "ack"}.
        unacknowledged -= 1
    send_output(task_id, data={"text": text})
    unacknowledged += 1
send_output(task_id, data={"end": True})
```

When the operator stops reading, the channel fills up, the acknowledgements stop and the
agent pauses. It continues once the operator reads again. The
[agent protocol](../agent-protocol.md) does not change: acknowledgements are ordinary task
input messages that only the two halves of the capability understand.

- Keep the window small: a whole window of messages should stay well below 4 MiB. A larger
  window helps only if the agent is slow to reach.
- If the capability also sends other input, such as keystrokes, the agent has to handle it
  while it waits for an acknowledgement.
- An agent that runs one task at a time also stops here after the task is cancelled: its next
  task arrives in place of the acknowledgement.

## Live state

Use `delivery=ChannelDelivery.LATEST` for output where only the present matters, such as a
live screen or a status line. `put()` then never waits for the operator: a message replaces
the previous one if that is still unread. An operator who attaches late, or whose
connection is slow, continues with the present instead of a backlog.

```python
from consortium.framework.channels import ChannelDelivery, ChannelDirection, ChannelSpec

ChannelSpec(
    name="status",
    direction=ChannelDirection.OUTPUT,
    delivery=ChannelDelivery.LATEST,
)
```

- Only `OUTPUT` channels can be `LATEST`. Pair one with an `INPUT` channel to take input.
- `put()` returns `True` if it replaced an unread message. If your messages build on each
  other, such as changes to a screen, send a complete one after that.
- The client receives up to `capacity` bytes ahead of what it has shown. Set `capacity`
  close to the size of your largest message to keep a slow client near the present.

## Concurrent input and output

The `EchoCapability` example above waits for an agent reply after every input line. An
interactive shell cannot block in lockstep because output can arrive at any time. Run the
input loop in a separate asyncio task:

```python
    async def on_execute(self) -> Success:
        stdin, stdout = self.channels["stdin"], self.channels["stdout"]

        async def forward_input() -> None:
            async for line in stdin:
                await self.send_to_agent(data={"stdin": line.decode()})
            await self.send_to_agent(data={"end_of_input": True})

        async with asyncio.TaskGroup() as task_group:
            forwarder = task_group.create_task(forward_input())
            while "exit_code" not in (output := await self.recv_from_agent()).data:
                await stdout.put(output.data["text"].encode())
            forwarder.cancel()
        return Success(message=f"Exited with code {output.data['exit_code']}.")
```

The keys in `data` are defined by the capability's own protocol with its agent.

## Content types

`content_type` tells clients how to display outbound data and capture inbound input. The
server forwards messages without inspecting or validating them, so the capability is
responsible for producing bytes that match its declared type.

| `ChannelContentType` | Payload format | Client rendering |
|---|---|---|
| `TEXT` | Chunk of a UTF-8 text stream; messages are concatenated, so a message may end mid-line or mid-character | Rendered line by line once each line completes, with control characters escaped |
| `TERMINAL` | UTF-8 terminal byte stream (program output or raw keystrokes) | Written directly to the terminal so colors and cursor movement work (with caveats when paired with [`TEXT` input](#raw-input)) |
| `JSON` | One complete JSON value per message | One JSON value per line |
| `BINARY` | Arbitrary bytes | Hex dump; `channel attach --save` writes raw bytes to a file |

When a task has multiple output channels, `task attach` prefixes every line with the
channel's name, which breaks terminal cursor-positioning sequences. Avoid pairing a
`TERMINAL` output channel with other output channels.

!!! warning "Terminal escape sequences"
    Use `ChannelContentType.TERMINAL` only for capabilities that require terminal control
    sequences. Raw output from the agent is written directly to the operator's terminal
    without escaping.

### Raw input

The `content_type` of an input channel controls how the client captures operator input.
Because each channel specifies its own `content_type`, input and output types can be
chosen independently:

| Input type | Output type | Use case |
|---|---|---|
| `TEXT` | `TEXT` | Line-oriented commands and plain text output |
| `TEXT` | `TERMINAL` | Line-oriented prompt with colored or formatted output (see note below on cursor movement) |
| `TERMINAL` | `TERMINAL` | Interactive shells and full-screen programs that react to single keypresses |

!!! note "Cursor movement with `TEXT` input"
    When paired with `TEXT` input, the client redraws its input prompt at the current
    cursor position after each output write and clears everything below it. End messages
    with complete lines so output stays above the prompt. If cursor positioning is needed,
    redraw the entire frame in a single message. If output must remain undisturbed on
    screen, use `TERMINAL` input or an output-only channel.

On a `TERMINAL` input channel, the client places the operator's terminal in raw mode and
forwards raw key bytes as they are pressed: for example, `b"w"`, `b"\r"` for Enter,
`b"\x1b[A"` for Up arrow, and `b"\x03"` for `Ctrl-C`. A single message may contain multiple
keystrokes. In raw mode, standard terminal behaviors are the responsibility of the
capability or agent:

- **Echo:** typed characters are not echoed locally (programs running inside a PTY echo
  input themselves).
- **Control keys:** `Ctrl-C` and `Ctrl-D` are forwarded as raw bytes and do not close
  input or detach the client. The operator detaches with `Ctrl-]`.

Because every keypress must round-trip to the agent before appearing, `TEXT` input is
better suited to agents with long check-in intervals. The operator's terminal dimensions
are not sent to the capability, so full-screen programs must assume a default size (such
as 80x24).

## Channel lifecycle

- **Capability completes, fails, or is cancelled:** the server ends the task's channels.
  `INPUT` channels close immediately. Unread outbound data remains buffered until an
  operator reads it, the task is deleted, or the owning agent is removed.
- **Operator detaches (`Ctrl-C`, or `Ctrl-]` on `TERMINAL` input):** neither direction
  closes. The capability continues running and another operator can attach later.
- **Operator ends input (`Ctrl-D` on `TEXT` input):** the capability's input iterator
  ends once all previously sent messages have been yielded.
- **Server stops:** channels exist only in memory, so unread buffered data is lost.

Only one operator can be attached to a channel at a time.

For full API details, see the
[Channels reference](../../../reference/framework/channels-reference.md).
