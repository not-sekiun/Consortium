# Running Listeners

A remote listener accepts incoming agent connections over any network transport protocol
and relays agent registration, task messages, and task outputs to the Consortium server
through `ListenerBridge`.

## Listener lifecycle

```mermaid
sequenceDiagram
    participant A as Agent
    participant P as Provider
    participant S as Server
    S->>P: StartListener (run_id, template_label, parameters)
    Note over P: Bind listening socket
    P->>S: StartListenerAck (accepted, endpoint)
    A->>P: Register
    P->>S: ListenerBridge.RegisterAgent
    S-->>P: agent_id
    P-->>A: agent_id
    loop While agent is connected
        A->>P: Request next task
        P->>S: ListenerBridge.GetNextTaskMessage
        S-->>P: header, chunks (or empty stream)
        P-->>A: Task message
        A->>P: Send task output
        P->>S: ListenerBridge.SubmitTaskMessage (header, chunks)
        S-->>P: SubmitTaskMessageResponse (delivered)
    end
    S->>P: StopListener (run_id)
    P->>S: StopListenerAck (accepted)
```

## Starting a listener

When `StartListener` arrives:

1. Bind the listening socket or initialize the transport endpoint first.
2. Send `StartListenerAck` **within 10 seconds**.
   - On success, set `accepted=True` and set `endpoint` to the address shown to operators
     (for example, `http://0.0.0.0:8080` or `tcp://127.0.0.1:4444`).
   - On failure (for example, if the port is already in use), set `accepted=False` and
     populate `error_message`.

Each listener start receives a fresh `run_id`. All `ListenerBridge` RPCs authorize against
`run_id`, so keep it internal to the provider and never expose it to agents.

!!! note
    Because the listener binds before sending `StartListenerAck`, an agent can occasionally
    connect before the server processes the acknowledgement. Until the server records the
    acknowledgement, `ListenerBridge` calls for that `run_id` return `PERMISSION_DENIED`.
    Allow agents to retry transient registration or check-in failures.

## Agent protocol encoding

Agent messages carried across `ListenerBridge` are serialized as UTF-8 JSON inside a
protobuf `bytes` field named `message_json`, following the schemas in
[Agent Protocol](../../framework-api/agents/agent-protocol.md).

- JSON is used instead of `google.protobuf.Struct` so that 64-bit integer values in task
  arguments and results do not lose precision as IEEE 754 doubles.
- Unknown JSON fields are rejected with `INVALID_ARGUMENT`.
- Binary data attached to task messages or task outputs is streamed separately in protobuf
  `chunk` frames rather than embedded in `message_json`.

## ListenerBridge RPCs

### `RegisterAgent`

Unary RPC that registers an agent with the server.

`message_json` must contain a valid registration message specifying either `payload_id` (the
payload the agent was built from) or `agent_type`, but not both. Populate `endpoint` and
`remote_ip` on the provider side if the agent omits them, since only the remote listener
observes the agent's network peer address.

```json title="Example registration message_json"
{"agent_type": "eula_multi", "hostname": "WS-1", "user": "alice", "remote_ip": "203.0.113.7", "endpoint": "203.0.113.7"}
```

Return the resulting `agent_id` to the agent. An `agent_id` remains valid across listener
restarts, so agents do not need to re-register when a listener is stopped and started again.
If an `ON_REGISTERED` hook on the agent's handler denies registration, or an operator removes
the agent before registration completes, the RPC fails with `FAILED_PRECONDITION` (distinct
from `INVALID_ARGUMENT` for malformed messages and `PERMISSION_DENIED` when the listener run
has ended).

`RegisterAgent` waits for each `ON_REGISTERED` hook in turn (up to 10 seconds per hook by default).
Allow time for all of them in the RPC deadline. The server sets the limit for each hook
with [`server.extensions.timeouts.agent_hook`](../../server-usage/server-configuration.md#extension-time-limits).

### `GetNextTaskMessage`

Server-streaming RPC that dequeues the next task launch or task input message for an agent:

- If a message is available, the server sends a `TaskMessageHeader` (`message_json` and an
  optional `payload` descriptor) followed by 64 KiB `chunk` frames if `payload` is present.
- If no message is available before `timeout_seconds` elapses, the server completes the
  stream without sending a header.

Set `timeout_seconds` to `0` for polling agents (returns immediately) or a positive value
for long-polling or persistent agent connections. Each call updates the agent's last
check-in timestamp.

!!! warning
    The server dequeues each task message once (at-most-once delivery). If the provider drops
    a message before delivering it to the agent, the server will not re-send it. Call
    `GetNextTaskMessage` only when the provider is ready to forward the message.

### `SubmitTaskMessage`

Client-streaming RPC that submits a task result from an agent:

1. Send `SubmitTaskMessageHeader` as the first message, containing `run_id`, `agent_id`,
   `message_json`, and an optional `payload` (`AgentPayload`).
2. If the task output includes binary content, set `payload` in the header (even if
   `filename` and `content_type` are unset) and stream the bytes in subsequent `chunk`
   messages (keeping each chunk well below the 4 MiB gRPC message limit, such as 64 KiB).
   Sending chunks without setting `payload` in the header fails with `INVALID_ARGUMENT`.

```json title="Example task output message_json"
{"task_id": "66c35c15-f69e-4c01-a91a-7af5443fbb26", "success": true, "message": "/home/alice", "data": {}}
```

Each call updates the agent's last check-in timestamp.

The response's `delivered` is `false` if the server dropped the output because the agent has
no such task running: the task has finished, was cancelled or never existed. This is normal
after an operator cancels a task, because the agent is not told and may still send its
result. Keep serving the agent.

### `ConsumeStage`

Server-streaming RPC that consumes a registered stage on behalf of the running listener and
streams its bytes:

1. Send `ConsumeStageRequest` with `run_id`, `identifier` (a stage UUID or unique opaque stage
   key), and optional `metadata_json` (a UTF-8 JSON object of at most 64 KiB recorded on the
   `STAGE_SERVED` event, such as `{"remote_ip": "203.0.113.7"}`; leave empty when there is no
   metadata).
2. The server validates the listener run and stage permissions (checking the stage's
   `allowed_listener_ids` against the listener identified by `run_id`), consumes one
   download against `max_downloads`, and streams a `StageHeader` (`stage_id`, `size`,
   `filename`, `content_type`, `is_archive`, and optional `key`) followed by 64 KiB `chunk`
   frames. For an empty file, only `StageHeader` with `size = 0` is sent.

If no stage matches `identifier`, the RPC fails with `NOT_FOUND`. If `metadata_json` is not
a valid UTF-8 JSON object or exceeds 64 KiB, it fails with `INVALID_ARGUMENT`. If the stage
is disabled, exhausted, not permitted on this listener, or its backing payload or asset is
missing, it fails with `FAILED_PRECONDITION`. If the listener run ends before delivery
completes, the RPC fails with `PERMISSION_DENIED`. If the server encounters a filesystem
error while reading or streaming the stage, or cannot access its database, it fails with
`INTERNAL`.

!!! warning
    Stage consumption is at-most-once: the download count and `STAGE_SERVED` event commit
    before the first byte is streamed. If the client disconnects, the listener stops, or an
    `INTERNAL` error arrives after `StageHeader` and some chunks have already been sent, a
    single-use stage (`max_downloads = 1`) is still consumed and a retry returns
    `FAILED_PRECONDITION`. Always verify that the total bytes received match
    `StageHeader.size` before treating the transfer as complete.

## Stopping, cancelling, and termination

- `StopListener` requests a graceful shutdown. Close the listener and reply with
  `StopListenerAck` within 30 seconds by default, or refuse with `accepted=False` to keep running.
- `CancelListener` forces immediate termination and expects no acknowledgement.
- `ListenerFinished` should be sent only when a listener terminates on its own (without a
  prior `StopListener` or `CancelListener`), for example due to a fatal socket error.

| Outcome                                                            | Listener state |
|--------------------------------------------------------------------|----------------|
| `StopListenerAck` with `accepted=True` within timeout              | `STOPPED` |
| `StopListenerAck` with `accepted=True` after server stop timeout   | `ERRORED` |
| `ListenerFinished` with `success=True`                             | `COMPLETED` |
| `ListenerFinished` with `success=False`                            | `ERRORED` (with `error_message`) |
| Operator cancels the listener                                      | `CANCELLED` |
| Provider disconnects while listener is active                      | `ERRORED` |

When a listener run ends, any in-flight `GetNextTaskMessage` RPC waiting for a task fails
with `PERMISSION_DENIED` and leaves queued task messages intact for future runs.

## Example listener provider

The example below implements a line-delimited JSON TCP listener. Place
[`provider.py`](connecting.md#base-python-provider) in the same directory.

```python title="listener.py"
import asyncio
import json
import sys

import provider_pb2 as pb2
import provider_pb2_grpc as pb2_grpc
import grpc
from provider import Provider, serve

POLL_SECONDS = 20

TEMPLATE = pb2.RegisterListenerTemplate(
    label="example.listeners.tcp_json",
    name="Example TCP listener",
    description="Exchanges newline-delimited JSON messages with agents over TCP.",
    version="0.1.0",
    authors=["you"],
    listener_type="tcp_json",
    options=[
        pb2.OptionSpec(
            name="host",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(string_value="127.0.0.1"),
                constraints=pb2.PrimitiveConstraints(value_type=pb2.VALUE_TYPE_STRING),
            ),
        ),
        pb2.OptionSpec(
            name="port",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(integer_value=4444),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_INTEGER,
                    greater_than_or_equal_to=1,
                    less_than_or_equal_to=65535,
                ),
            ),
        ),
    ],
)


class TcpListener(Provider):
    name = "example-listener"

    def __init__(self, channel):
        super().__init__(channel)
        self.bridge = pb2_grpc.ListenerBridgeStub(channel)
        self.listeners: dict[str, asyncio.Server] = {}

    async def run(self) -> None:
        try:
            await super().run()
        finally:  # (1)!
            for run_id in list(self.listeners):
                self.end_listener(run_id)

    async def register(self) -> None:
        await self.send(register_listener_template=TEMPLATE)

    async def handle(self, kind, command, tasks) -> None:
        match kind:
            case "start_listener":
                await self.start_listener(command)
            case "stop_listener":
                self.end_listener(command.run_id)
                ack = pb2.StopListenerAck(run_id=command.run_id, accepted=True)
                await self.send(stop_listener_ack=ack)
            case "cancel_listener":
                self.end_listener(command.run_id)

    async def start_listener(self, start: pb2.StartListener) -> None:
        host = start.parameters["host"].primitive.string_value
        port = start.parameters["port"].primitive.integer_value
        ack = pb2.StartListenerAck(run_id=start.run_id)

        async def on_connect(reader, writer):
            await self.serve_agent(start.run_id, reader, writer)

        try:
            self.listeners[start.run_id] = await asyncio.start_server(
                on_connect, host, port
            )
            ack.accepted, ack.endpoint = True, f"tcp://{host}:{port}"
        except OSError as exc:  # (2)!
            ack.error_message = str(exc)
        await self.send(start_listener_ack=ack)

    def end_listener(self, run_id: str) -> None:
        if server := self.listeners.pop(run_id, None):
            server.close()
            server.close_clients()

    async def serve_agent(self, run_id, reader, writer) -> None:
        try:
            registration = json.loads(await reader.readline())
            remote_ip = writer.get_extra_info("peername")[0]
            registration.setdefault("endpoint", remote_ip)  # (3)!
            registration.setdefault("remote_ip", remote_ip)
            response = await self.bridge.RegisterAgent(
                pb2.RegisterAgentRequest(
                    run_id=run_id, message_json=json.dumps(registration).encode()
                )
            )
            agent_id = response.agent_id
            writer.write(json.dumps({"agent_id": agent_id}).encode() + b"\n")

            async with asyncio.TaskGroup() as tasks:
                sending = tasks.create_task(self.send_tasks(run_id, agent_id, writer))
                async for line in reader:
                    await self.bridge.SubmitTaskMessage(
                        self.task_output(run_id, agent_id, line)
                    )
                sending.cancel()  # (4)!
        except* (grpc.aio.AioRpcError, OSError, ValueError) as errors:
            print("agent dropped:", *errors.exceptions)
        finally:
            writer.close()

    async def send_tasks(self, run_id, agent_id, writer) -> None:
        while True:
            request = pb2.GetNextTaskMessageRequest(
                run_id=run_id, agent_id=agent_id, timeout_seconds=POLL_SECONDS
            )
            message, payload = None, b""
            async for part in self.bridge.GetNextTaskMessage(request):  # (5)!
                if part.WhichOneof("part") == "header":
                    message = json.loads(part.header.message_json)
                else:
                    payload += part.chunk
            if message is None:
                continue
            if payload:
                message["payload_hex"] = payload.hex()
            writer.write(json.dumps(message).encode() + b"\n")
            await writer.drain()

    async def task_output(self, run_id, agent_id, message_json):
        yield pb2.SubmitTaskMessageRequest(
            header=pb2.SubmitTaskMessageHeader(
                run_id=run_id, agent_id=agent_id, message_json=message_json
            )
        )


if __name__ == "__main__":
    asyncio.run(serve(TcpListener, sys.argv[1]))
```

1. Closes all local listening sockets if the gRPC session drops.
2. Reports bind failures (such as a port already in use) back in `StartListenerAck`.
3. Populates `endpoint` and `remote_ip` from the peer socket when omitted by the agent.
4. Stops polling for tasks once the agent closes its TCP connection.
5. Waits up to `POLL_SECONDS` for a task; an empty stream means no task arrived.

!!! warning
    This example omits transport encryption, message size caps on the agent socket, and
    binary task output forwarding for brevity.

Start the provider against a server running with `--grpc`:

```shell
python listener.py 127.0.0.1:50051
```

Once `example.listeners.tcp_json accepted` is printed, create and start the listener in the
client:

```text
listeners
template list
use <template_id>
create
```

Connect a test client (for example, `ncat 127.0.0.1 4444`) and send a registration line:

```json
{"agent_type": "eula_multi", "hostname": "WS-1"}
```

The listener responds with an `agent_id` and the agent appears in the client. Tasking the
agent with `pwd` delivers a task line:

```json
{"task_id": "66c35c15-f69e-4c01-a91a-7af5443fbb26", "command": "pwd", "arguments": {}, "data": {}}
```

Reply with the matching `task_id` to complete the task:

```json
{"task_id": "66c35c15-f69e-4c01-a91a-7af5443fbb26", "success": true, "message": "/home/alice"}
```
