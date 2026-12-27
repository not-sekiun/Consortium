# Capability Channels

A channel lets an operator exchange data with a capability while its task runs: output
that appears as it is produced, input typed at a prompt, or both. Use one for a shell, a
log that is followed or anything else the operator watches or steers.

A channel runs between the capability on the server and one attached operator. The agent
takes no part in it: the capability still talks to the agent with `send_to_agent` and
`recv_from_agent`, and passes on what it wants to.

| To report | Use |
|---|---|
| The outcome of the task | `Success` or `Failure` |
| Something worth keeping with the task | `self.event_logger` |
| How far along the task is | `self.event_logger.update_progress(...)` |
| Live output, or input from the operator | A channel. What was read from it is not kept |

## Declaring channels

Declare `channels` as a set of `ChannelSpec` objects. This capability sends each line the
operator types to the agent, and shows what the agent answers:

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

The server opens the channels for each task before the capability runs, and
`self.channels` holds them by name. The client lists them when the operator tasks the
agent, and `task attach <task_id>` attaches to them (see
[Attaching to Channels](../../../client-usage/agents/attaching-to-channels.md)).

| `ChannelSpec` parameter | Description |
|---|---|
| `name` | Names the channel in `self.channels` and prefixes its output in the client. Unique within the capability |
| `direction` | `OUTPUT` to the operator, `INPUT` from the operator, or `BIDIRECTIONAL` |
| `content_type` | What the messages hold, see [below](#content-types). Defaults to `ChannelContentType.TEXT` |
| `capacity` | The most bytes buffered in each direction, and the largest message. Defaults to 2 MiB. A client cannot send more than 16 MiB in one message, whatever the capacity |

Prefer an `INPUT` and an `OUTPUT` channel to one `BIDIRECTIONAL` channel, unless the input and
output belong together, as in a terminal program. Closing the output of a `BIDIRECTIONAL`
channel disconnects the operator, who has to attach again to go on sending.

## Sending and receiving

| Call | What it does |
|---|---|
| `await channel.put(message)` | Sends `bytes`. Waits while the buffer is full |
| `async for message in channel` | Receives each message as `bytes`, until the operator has ended the input and all of it was read |
| `await channel.get()` | Returns only the next message, or `END_OF_STREAM` where the loop above would end |
| `await channel.close()` | Ends the output early. The server does this when the capability finishes |

The client sends each line the operator enters as one message ending in a newline. On a
`TERMINAL` channel it sends every key as it is pressed instead, see [below](#raw-input).

!!! warning "Output that nobody reads holds the capability up"
    Nobody has to be attached. `put` buffers messages up to the channel's `capacity`, then
    waits until an operator attaches and reads. Do not put output on a channel if the task
    has to finish without anyone reading it, or limit the wait with `asyncio.timeout`.

## Input and output at the same time

The capability above waits for an answer to every line. A shell cannot: output arrives
whenever the agent has some. Read the input in a task of its own:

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

The keys in `data` are this capability's own protocol with its agent.

## Content types

`content_type` tells a client how to show a channel. The server passes messages on without
looking at them, so sending what the type promises is up to the capability.

| `ChannelContentType` | What a message holds | How the client shows it |
|---|---|---|
| `TEXT` | Part of a UTF-8 text. Messages are joined, so one can end anywhere, even within a character | As text, a line once it is complete, with control characters spelled out |
| `TERMINAL` | Part of what a terminal program and its terminal send each other, as UTF-8 | As is, so colors and cursor movement work (with [`TEXT` input](#raw-input), only within limits) |
| `JSON` | One complete JSON value | One value per line |
| `BINARY` | Any other bytes | As hex. `channel attach --save` writes them to a file |

If a task has several output channels, `task attach` puts the channel's name before every
line, which garbles cursor movement. Let a `TERMINAL` channel be the only one that sends
output.

Use the terminal type only for programs that need it: whatever the agent sends then controls
the operator's terminal.

### Raw input

The type also decides how the operator types. Each channel has its own, so choose them
separately:

| Input | Output | Suits |
|---|---|---|
| `TEXT` | `TEXT` | Commands and plain answers |
| `TEXT` | `TERMINAL` | Lines typed at a prompt, answers in color. See the note below on moving the cursor |
| `TERMINAL` | `TERMINAL` | A shell or another program that reacts to single keys |

!!! note "Moving the cursor above a prompt"
    With `TEXT` input, the client draws its prompt again after each output, where the cursor
    is, and clears what is below. End every message with a complete line and the prompt stays
    out of the way. To move the cursor, redraw the whole picture in one message. If the output
    has to stay as it was drawn, use `TERMINAL` input or take none.

On a `TERMINAL` channel that takes input, the client passes on what the terminal sends for each
key: `b"w"`, `b"\r"` for Enter, `b"\x1b[A"` for the up arrow, `b"\x03"` for Ctrl-C. A message can
hold several keys. This is a terminal's raw mode, so what a terminal otherwise does is up to the
capability or its agent:

- **Showing what is typed.** A program in a pseudo-terminal does this itself.
- **Ending.** Ctrl-C and Ctrl-D arrive as keys and do not end the input. The operator only has
  Ctrl-], which detaches.

Every key travels to the agent and back before the operator sees it, so prefer `TEXT` input for
an agent that checks in rarely. The size of the operator's terminal is not passed on: a
full-screen program has to assume one, such as 80 by 24.

## When channels end

- **The capability finishes, fails or is cancelled:** the server ends its channels. `INPUT`
  channels close at once. Output that was not read yet stays until an operator reads it, the
  task is deleted or its agent is removed.
- **The operator detaches** (Ctrl-C, or Ctrl-] with raw input): nothing ends. The capability goes on, and anyone can
  attach and continue.
- **The operator ends the input** (Ctrl-D): the loop over the input ends once it has
  returned everything sent before.
- **The server stops:** what was not read is lost, since channels are only kept in memory.

One operator can be attached to a channel at a time.

For every member, see the [Channels reference](../../../reference/framework/channels-reference.md).
