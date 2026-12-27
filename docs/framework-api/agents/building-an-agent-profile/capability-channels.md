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
from consortium.framework.channels import END_OF_STREAM, ChannelDirection, ChannelSpec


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
        while (line := await stdin.get()) is not END_OF_STREAM:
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
| `content_type` | What the messages hold, see [below](#content-types). Defaults to `text/plain` |
| `capacity` | The most bytes buffered in each direction, and the largest message. Defaults to 2 MiB |

Prefer an `INPUT` and an `OUTPUT` channel to one `BIDIRECTIONAL` channel. An operator who
ends the input of a `BIDIRECTIONAL` channel is disconnected from its output too, and has to
attach again to read the rest.

## Sending and receiving

| Call | What it does |
|---|---|
| `await channel.put(message)` | Sends `bytes`. Waits while the buffer is full |
| `await channel.get()` | Returns the next message as `bytes`, or `END_OF_STREAM` once the operator has ended the input and all of it was read |
| `await channel.close()` | Ends the output early. The server does this when the capability finishes |

The client sends each line the operator enters as one message ending in a newline.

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
            while (line := await stdin.get()) is not END_OF_STREAM:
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

| Content type | What a message holds | How the client shows it |
|---|---|---|
| `text/plain`, or any `text/*` | Part of a UTF-8 text. Messages are joined, so one can end anywhere, even within a character | As text, with control characters spelled out |
| `application/vnd.consortium.terminal` | Part of the output of a terminal program, as UTF-8 | As is, so colors and cursor movement work |
| `application/json`, or any `*+json` | One complete JSON value | One value per line |
| Anything else, such as `application/octet-stream` | Bytes | As hex. `channel attach --save` writes them to a file |

Use the terminal type only for programs that need it: whatever the agent sends then controls
the operator's terminal. Input is sent a line at a time and the size of the operator's
terminal is not passed on, so full-screen programs do not work.

## When channels end

- **The capability finishes, fails or is cancelled:** the server ends its channels. `INPUT`
  channels close at once. Output that was not read yet stays until an operator reads it, the
  task is deleted or its agent is removed.
- **The operator detaches** (Ctrl-C): nothing ends. The capability goes on, and anyone can
  attach and continue.
- **The operator ends the input** (Ctrl-D): `get` returns `END_OF_STREAM` once it has
  returned everything sent before.
- **The server stops:** what was not read is lost, since channels are only kept in memory.

One operator can be attached to a channel at a time.

For every member, see the [Channels reference](../../../reference/framework/channels-reference.md).
