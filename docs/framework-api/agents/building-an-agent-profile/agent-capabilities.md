# Agent Capabilities

Capabilities are the commands an agent can execute. Each capability is a
`BaseAgentCapability` subclass that handles one command end-to-end: sending the task to
the agent, awaiting its response, and returning a result.

## The capability lifecycle

```
execute(task_launch_message) called by the framework
  -> on_launch(task_launch_message)    # mutate or deny before the message is sent
  -> framework transmits message to the agent
  -> on_execute()               # await and interpret the agent's response(s)
  -> returns Success, Failure, or None
```

## Writing a custom BaseAgentCapability

When a capability requires a multi-message exchange (file download, interactive shell,
streaming output), subclass `BaseAgentCapability` directly and override `on_launch`
and/or `on_execute`:

```python
import pathlib

from consortium.framework.agents import (
    BaseAgentCapability,
    Failure,
    Success,
    TaskLaunchMessageModel,
)
from consortium.framework.options import SingleValueOption


class DownloadCapability(BaseAgentCapability):
    name = "download"
    description = "Download a file from the agent to the server."
    authors = {"Your Name"}
    options = {
        SingleValueOption(
            name="source",
            description="Absolute path on the agent to download.",
            required=True,
            value_type=str,
        ),
        SingleValueOption(
            name="destination",
            description="Local directory to save the file into.",
            required=False,
            value_type=str,
        ),
    }

    async def on_launch(
        self, task_message: TaskLaunchMessageModel
    ) -> TaskLaunchMessageModel:
        # Remove destination before sending -- it is a server-side concern only
        task_message.arguments.pop("destination", None)
        return task_message

    async def on_execute(self) -> Success | Failure | None:
        # First message: metadata header sent by the agent
        header = await self.recv_from_agent()
        if not header.success:
            return Failure(task_output_message=header)

        filename = pathlib.Path(header.data["path"]).name
        total_bytes = header.data.get("size", 0)
        received = 0
        chunks = []

        await self.event_logger.update_progress(
            message=f"Starting download of '{filename}'.",
            percent_complete=0,
        )

        # Subsequent messages: binary chunks until end-of-transfer
        while True:
            msg = await self.recv_from_agent()
            if not msg.success:
                return Failure(task_output_message=msg)

            msg_type = msg.data.get("type")
            if msg_type == "chunk":
                if msg.payload is None:
                    return Failure(message="Chunk message has no payload.")
                chunk = await msg.payload.read()
                chunks.append(chunk)
                received += len(chunk)
                pct = round(received / total_bytes * 100, 1) if total_bytes else 0
                await self.event_logger.update_progress(
                    message=f"Downloading '{filename}': {received}/{total_bytes} bytes",
                    percent_complete=pct,
                )
            elif msg_type == "end_of_transfer":
                break
            else:
                return Failure(message=f"Unexpected message type: {msg_type}")

        await self.services.agent_file_manager.create_artifact_file(
            content=b"".join(chunks),
            name=filename,
        )
        await self.event_logger.artifact(message=f"Downloaded '{filename}'")
        return Success(message=f"Download of '{filename}' complete.")
```

!!! note "Saving artifacts to the repository"
    Calling `await self.event_logger.artifact(...)` records an `ARTIFACT` event in the task's
    event log, but it does **not** persist any data in the artifacts repository. To store
    downloaded files or directories as repository artifacts attributed to the agent, use
    `self.services.agent_file_manager`: `create_artifact_file(...)` for in-memory or
    streamed content, `add_artifact_file(...)` to register an existing file on disk
    (useful for large downloads streamed into a temporary file), or
    `add_artifact_directory(...)` for directories. `read_artifact(...)`,
    `update_artifact(...)` and `delete_artifact(...)` work on artifacts that are already
    stored, whichever agent produced them.

## on_launch

`on_launch(task_launch_message)` is called before the message is transmitted. Return
the (possibly modified) `TaskLaunchMessageModel` to proceed. To deny the launch without
sending anything, raise `AgentCapabilityLaunchError`:

```python
from consortium.framework.signal_exceptions import AgentCapabilityLaunchError


async def on_launch(self, task_launch_message):
    if not self._check_precondition():
        raise AgentCapabilityLaunchError("Precondition not met.")
    return task_launch_message
```

Common uses: stripping server-side arguments before the agent sees them, mutating
arguments based on the agent's known state, or aborting a task that cannot proceed.

`self.task_launch_message` is a copy of the incoming message captured before
`on_launch()` runs. Changes made by this hook, including returning a replacement
message, are sent to the agent but are not reflected in that snapshot.

## on_execute

`on_execute()` is called after the initial message has been sent. Use the inherited
communication methods to exchange messages with the agent:

| Method                                                                     | Direction       | Notes                                                                                       |
|----------------------------------------------------------------------------|-----------------|---------------------------------------------------------------------------------------------|
| `await self.recv_from_agent(timeout=None)`                                 | Agent -> server | Blocks until the next `TaskOutputMessageModel` arrives for this task                        |
| `await self.send_to_agent(data={}, payload=b"")`                           | Server -> agent | Sends a `TaskInputMessageModel` for multi-turn exchanges                                    |
| `await self.send_and_recv_from_agent(data={}, payload=None, timeout=None)` | Round trip      | Sends a task-input message, then waits for its reply; `timeout` covers the whole round trip |

`recv_from_agent` blocks until the agent submits a result with the matching `task_id`.
Call it once per expected message. For multi-message exchanges the agent must submit
multiple results with the same `task_id` until the exchange is complete.

To exchange data with the operator while the task runs, declare
[channels](capability-channels.md).

## Cancellation and cleanup

When an operator cancels a task (`task cancel <task_id>`) or removes the owning agent,
the framework cancels the capability's asyncio task (`asyncio.CancelledError`), closes
and discards both task message queues immediately, and allows a short grace period (5
seconds) for `with`, `async with`, and `try...finally` cleanup blocks to unwind.

- Always release server-side resources (temporary directories, open files, handles) in
  context managers or `finally` blocks.
- Always let `asyncio.CancelledError` propagate rather than catching and suppressing it.
- Do not attempt to send messages to the agent during cancellation cleanup: the task's
  outbox is already closed. Cancellation is server-side only; if a capability or agent
  needs cooperative or active remote abort, design it into the capability's own
  `TaskInputMessage` / `TaskOutputMessage` protocol or as a dedicated capability (see
  [Agent Protocol](../agent-protocol.md#cancellation-preemption-and-error-recovery)).

## Emitting task events

Use these methods to record structured output into the task's event stream. They can be
called from `on_execute()` at any point:

| Method                                                                     | When to use                                                                                                          |
|----------------------------------------------------------------------------|----------------------------------------------------------------------------------------------------------------------|
| `await self.event_logger.update_progress(message, percent_complete, data)` | Ephemeral progress update; overwrites the current status without adding a permanent event                            |
| `await self.event_logger.success(message, data)`                           | Log a SUCCESS event log entry visible in the task timeline                                                           |
| `await self.event_logger.info(message, data)`                              | Log an INFO event log entry                                                                                          |
| `await self.event_logger.failure(message, data)`                           | Log a FAILURE event log entry                                                                                        |
| `await self.event_logger.warning(message, data)`                           | Log a WARNING event log entry                                                                                        |
| `await self.event_logger.error(message, data)`                             | Log an ERROR event log entry                                                                                         |
| `await self.event_logger.artifact(message, data)`                          | Log an ARTIFACT event log entry (does not store a repository artifact; pair with `self.services.agent_file_manager`) |

These calls do not fail the task when the server's database is briefly unavailable. A log
entry is retried for a few seconds and then dropped, and a progress update is skipped. The
server's log notes both.

## TaskOutputMessageModel

The object returned by `recv_from_agent()`:

| Field     | Type              | Description                                         |
|-----------|-------------------|-----------------------------------------------------|
| `task_id` | `uuid.UUID`       | Must match the task ID sent to the agent            |
| `success` | `bool`            | Whether the agent considers the response successful |
| `message` | `str`             | Human-readable result description                   |
| `data`    | `dict`            | Structured result payload                           |
| `payload` | `Payload \| None` | Optional binary output                              |

When a payload is present, use `await payload.read()` to obtain all its bytes, or
`async for chunk in payload` to process it incrementally. Both work whether its
storage is in memory or on disk. `payload.size` reports the byte count without
reading the contents. Reading the whole payload materializes it in memory; prefer
iteration when the whole byte sequence is not needed at once.

## Success and Failure

`on_execute()` must return `Success`, `Failure`, or `None`. Both accept either an
existing `task_output_message` to wrap, or `message` and `data` keyword arguments:

```python
return Success(message="Command completed.", data={"stdout": output})
return Failure(message="Agent returned non-zero exit code.", data={"exit_code": 1})
return Failure(task_output_message=header)  # wrap an existing message model
```

## What lives on self

| Attribute                      | Type                              | Description                                                                                                                                        |
|--------------------------------|-----------------------------------|----------------------------------------------------------------------------------------------------------------------------------------------------|
| `self.name`                    | `str`                             | Capability name (class attribute; routes task dispatch)                                                                                            |
| `self.description`             | `str`                             | Human-readable description                                                                                                                         |
| `self.authors`                 | `set[str]`                        | Author identifiers                                                                                                                                 |
| `self.requires_admin`          | `bool`                            | Whether elevated privileges are required                                                                                                           |
| `self.supported_oses`          | `set[SupportedOS]`                | Platform restrictions                                                                                                                              |
| `self.options`                 | `dict`                            | Name-keyed option definitions (converted from set at class definition)                                                                             |
| `self.channels`                | `dict`                            | The task's open [channels](capability-channels.md) by name                                                                                         |
| `self.mitre_attack_techniques` | `list`                            | Resolved MITRE ATT&CK technique objects                                                                                                            |
| `self.opsec_level`             | `OpSec \| None`                   | Declared OPSEC safety classification, or `None` if unspecified                                                                                     |
| `self.task_launch_message`     | `TaskLaunchMessageModel \| None`  | Input snapshot captured by the most recent `execute()` before `on_launch()`                                                                        |
| `self.agent`                   | `AgentProtocol`                   | The agent this execution is running against                                                                                                        |
| `self.task`                    | `Task`                            | The task record for this execution, including its identity and task-scoped state                                                                   |
| `self.services`                | `AgentCapabilityServicesProtocol` | [Shared extension services](../../../reference/services/services-overview.md) plus `agent_file_manager` (`AgentFileManagerService`) for this agent |

`SupportedOS` is a `StrEnum` with values `WINDOWS`, `LINUX`, `MACOS`, `ANDROID`, `IOS`,
and `ANY`. The class attributes `SupportedOS.DESKTOP` and `SupportedOS.MOBILE` are
pre-built convenience sets:

```python
supported_oses = SupportedOS.DESKTOP  # {WINDOWS, LINUX, MACOS}
supported_oses = SupportedOS.MOBILE  # {ANDROID, IOS}
supported_oses = {SupportedOS.WINDOWS, SupportedOS.LINUX}  # explicit set
```

## Declaring OPSEC safety

Use `OpSec` on the capability class to declare its expected detection footprint. Each
tier carries a default static description explaining what the tier means, and accepts an
optional `reason` for capability-specific prose. Leaving `opsec_level` unset (`None`)
means no OPSEC level is declared.

```python
from consortium.framework.agents import BaseAgentCapability, OpSec


class DelayCapability(BaseAgentCapability):
    name = "delay"
    description = "Configure the delay between agent check-ins."
    opsec_level = OpSec.SILENT


class ShellCapability(BaseAgentCapability):
    name = "shell"
    description = "Execute a shell command on the agent."
    opsec_level = OpSec.HIGH(
        reason="Spawns a child shell process, which most EDRs log and flag."
    )
```

Available tiers, from lowest to highest detection footprint:

- `OpSec.SILENT`: Pure implant-internal actions with no new host or network telemetry
  beyond normal beaconing.
- `OpSec.LOW`: In-process native API calls that look like ordinary application behavior.
- `OpSec.MODERATE`: Common but monitored surfaces; detectable by a tuned SOC but rarely
  alert by default.
- `OpSec.HIGH`: Behavior that most EDRs log or flag.
- `OpSec.CRITICAL`: High-fidelity detections that often alert immediately.
