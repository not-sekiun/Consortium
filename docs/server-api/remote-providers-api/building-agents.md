# Building Agents

When an operator starts a generator backed by a remote agent template, the server sends
`StartBuild` over `ProviderControl.Connect`. The provider builds the agent artifact, uploads
the payload through `GeneratorBridge.UploadPayload`, and reports completion with
`BuildFinished`.

## Build lifecycle

```mermaid
sequenceDiagram
    participant S as Server
    participant P as Provider
    S->>P: StartBuild (build_id, template_label, payload_id, parameters)
    P->>S: StartBuildAck (accepted)
    P->>S: BuildStepUpdate (compile, RUNNING)
    P->>S: BuildLogEntry, BuildProgress
    P->>S: BuildStepUpdate (compile, COMPLETED)
    rect rgba(128, 128, 128, 0.15)
        Note over S,P: GeneratorBridge.UploadPayload (separate RPC stream)
        P->>S: UploadPayloadHeader
        P->>S: chunk, chunk, ...
        S-->>P: UploadPayloadResponse (bytes_received)
    end
    P->>S: BuildFinished (success)
```

1. **Acknowledge `StartBuild` within 10 seconds.** Send `StartBuildAck` before starting the
   actual compilation work. If no acknowledgement arrives within 10 seconds, the server
   fails the start and sends `CancelBuild`. To reject a build (for example, due to
   incompatible parameters or resource limits), set `accepted=False` and populate
   `error_message`.
2. **Report build status (optional).** While the build runs, the provider may send any of
   the following events for operator visibility:
    - `BuildStepUpdate`: updates the state (`RUNNING`, `COMPLETED`, `ERRORED`) of a step
      declared in the template's `build_steps`.
    - `BuildLogEntry`: appends a log entry to the generator's event log.
    - `BuildProgress`: updates completion progress from `0` to `100` with an optional
      message.
3. **Upload the payload.** Stream the build output through `GeneratorBridge.UploadPayload`
   and wait for `UploadPayloadResponse`. Because gRPC does not guarantee ordering across
   separate HTTP/2 streams, always wait for the upload RPC to return before sending
   `BuildFinished` on `ProviderControl.Connect`.
4. **Finish the build.** Send `BuildFinished` with `success=True` or `success=False` (and
   `error_message` on failure). Once sent, `build_id` and `payload_id` are invalidated. Any
   build step still in `RUNNING` inherits the build's final outcome.

!!! warning
    The server does not verify that a payload was uploaded when `BuildFinished` reports
    `success=True`. Completing a build without uploading a payload leaves the generator in
    `COMPLETED` with no downloadable artifact.

## Uploading payloads

`GeneratorBridge.UploadPayload` is a client-streaming RPC. Send an `UploadPayloadHeader` as
the first message, followed by zero or more `chunk` messages containing raw bytes, then
close the client stream.

| Header field     | Description |
|------------------|-------------|
| `session_id`     | Session ID returned in `Welcome`. |
| `build_id`       | Build ID from `StartBuild`. |
| `payload_id`     | Payload ID from `StartBuild`. |
| `name`           | Filename or directory name shown to operators. |
| `description`    | Optional payload description shown to operators. |
| `archive_format` | Optional archive format (`zip`, `tar`, `gztar`, `bztar`, or `xztar`). When set, the server unpacks the uploaded bytes and stores the payload as a directory. |
| `sha256_hex`     | Optional lowercase or uppercase hex SHA-256 digest of the uploaded bytes. If set and the digest does not match, the server rejects the upload with `DATA_LOSS`. |
| `payload_data`   | Optional JSON object (`google.protobuf.Struct`) stored as metadata alongside the payload. |

Individual gRPC messages are limited to 4 MiB; chunk sizes around 64 KiB keep memory usage
predictable and stay well below the limit.

A failed upload can be retried while the build is still active. Once an upload succeeds, a
second upload for the same build fails with `ALREADY_EXISTS`. See
[UploadPayload status codes](message-reference.md#uploadpayload) for all failure conditions.

Compile or embed `payload_id` into the generated agent binary so that when the agent
registers through a listener, the server can associate the agent with this payload.

## Stopping and cancelling builds

Operators can either request a graceful stop (`StopBuild`) or force immediate cancellation
(`CancelBuild`):

| Behavior           | `StopBuild` | `CancelBuild` |
|--------------------|-------------|---------------|
| Semantics          | Requests graceful shutdown; the provider may refuse. | Immediate termination; the server has already ended the build. |
| Response required  | `StopBuildAck` within 30 seconds | None |
| If refused or late | If refused, the build continues. If accepted after the 30-second timeout, the build ends as `ERRORED`. | Not applicable |

Ignore `CancelBuild` for unknown build IDs, as the build may have finished while the command
was in flight. Similarly, the server ignores late build events received after a build has
already ended.

### Resulting generator states

| Outcome                                                        | Generator state |
|----------------------------------------------------------------|-----------------|
| `BuildFinished` with `success=True`                            | `COMPLETED` |
| `BuildFinished` with `success=False`                           | `ERRORED` (with `error_message`) |
| `StopBuildAck` with `accepted=True` within timeout             | `STOPPED` |
| `StopBuildAck` with `accepted=True` after server stop timeout  | `ERRORED` |
| Operator cancels the generator                                 | `CANCELLED` |
| Provider disconnects while build is active                     | `ERRORED` |

## Example generator provider

The example below registers an agent template that generates a text file from two options
and uploads it through `GeneratorBridge.UploadPayload`. Place
[`provider.py`](connecting.md#base-python-provider) in the same directory and ensure the
built-in `eula_multi` agent handler is loaded on the server.

```python title="generator.py"
import asyncio
import hashlib
import sys

import generator_provider_pb2 as pb2
import generator_provider_pb2_grpc as pb2_grpc
from provider import Provider, serve

CHUNK_SIZE = 64 * 1024

TEMPLATE = pb2.RegisterTemplate(
    request_id="note-template",
    label="example.agents.note",
    name="Example note",
    description="Generates a text file from the configured build options.",
    version="0.1.0",
    authors=["you"],
    agent_type="eula_multi",
    compatible_listener_types=["http_consortium"],
    options=[
        pb2.OptionSpec(
            name="greeting",
            description="Text line to repeat.",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(string_value="hello"),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_STRING, maximum_length=64
                ),
            ),
        ),
        pb2.OptionSpec(
            name="count",
            description="Number of lines to write.",
            required=True,
            single_value=pb2.SingleValueOption(
                default_value=pb2.Primitive(integer_value=3),
                constraints=pb2.PrimitiveConstraints(
                    value_type=pb2.VALUE_TYPE_INTEGER,
                    greater_than_or_equal_to=1,
                    less_than_or_equal_to=100,
                ),
            ),
        ),
    ],
    build_steps=[
        pb2.BuildStepSpec(name="render", description="Generates the output bytes."),
        pb2.BuildStepSpec(
            name="upload", description="Uploads the payload to the server."
        ),
    ],
)


class NoteGenerator(Provider):
    name = "example-generator"

    def __init__(self, channel):
        super().__init__(channel)
        self.bridge = pb2_grpc.GeneratorBridgeStub(channel)
        self.builds: dict[str, asyncio.Task] = {}

    async def register(self) -> None:
        await self.send(register_template=TEMPLATE)

    async def handle(self, kind, command, tasks) -> None:
        match kind:
            case "start_build":
                ack = pb2.StartBuildAck(build_id=command.build_id, accepted=True)
                await self.send(start_build_ack=ack)  # (1)
                self.builds[command.build_id] = tasks.create_task(self.build(command))
            case "stop_build":
                self.end_build(command.build_id)
                ack = pb2.StopBuildAck(build_id=command.build_id, accepted=True)
                await self.send(stop_build_ack=ack)
            case "cancel_build":  # (2)
                self.end_build(command.build_id)

    def end_build(self, build_id: str) -> None:
        if task := self.builds.pop(build_id, None):
            task.cancel()

    async def build(self, start: pb2.StartBuild) -> None:
        finished = pb2.BuildFinished(build_id=start.build_id, success=True)
        try:
            await self.report(start, "render", pb2.BUILD_STEP_STATE_RUNNING)
            greeting = start.parameters["greeting"].primitive.string_value
            count = start.parameters["count"].primitive.integer_value
            content = "\n".join([greeting] * count).encode()
            await self.report(start, "render", pb2.BUILD_STEP_STATE_COMPLETED)

            await self.report(start, "upload", pb2.BUILD_STEP_STATE_RUNNING)
            await self.bridge.UploadPayload(self.upload(start, content))  # (3)
            await self.report(start, "upload", pb2.BUILD_STEP_STATE_COMPLETED)
        except Exception as exc:
            finished.success = False
            finished.error_message = str(exc)
        self.builds.pop(start.build_id, None)
        await self.send(build_finished=finished)

    async def report(self, start, step_name, state) -> None:
        update = pb2.BuildStepUpdate(
            build_id=start.build_id, step_name=step_name, state=state
        )
        await self.send(build_step_update=update)

    async def upload(self, start, content):
        yield pb2.UploadPayloadRequest(
            header=pb2.UploadPayloadHeader(
                session_id=self.session_id,
                build_id=start.build_id,
                payload_id=start.payload_id,
                name="note.txt",
                sha256_hex=hashlib.sha256(content).hexdigest(),
            )
        )
        for offset in range(0, len(content), CHUNK_SIZE):
            yield pb2.UploadPayloadRequest(chunk=content[offset : offset + CHUNK_SIZE])


if __name__ == "__main__":
    asyncio.run(serve(NoteGenerator, sys.argv[1]))
```

1. Sends `StartBuildAck` immediately and runs the build in a background task.
2. `CancelBuild` does not take an acknowledgement.
3. Awaits `UploadPayload` completion before sending `BuildFinished`. Raises `AioRpcError`
   if the server rejects the upload.

Start the provider against a server running with `--grpc`:

```shell
python generator.py 127.0.0.1:50051
```

Once `note-template accepted` is printed, create and run a generator from the client's
[Generators interpreter](../../client-usage/agent-generators/setting-up-agent-generators.md):

```text
generators
template list
use <template_id>
set greeting hi
create
```

When the build completes, `note.txt` is stored as the generator's payload.
