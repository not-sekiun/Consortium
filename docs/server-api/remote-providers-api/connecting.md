# Connecting and Sessions

This page covers generating gRPC client code, authenticating a channel, managing the
`ProviderControl.Connect` session lifecycle, and verifying connectivity.

## Generating client code

Generate client stubs from `proto/consortium/provider/v1/generator_provider.proto` in the
repository.

=== "Python"

    Copy `generator_provider.proto` into your provider project directory and run:

    ```shell
    pip install grpcio grpcio-tools protobuf
    python -m grpc_tools.protoc --proto_path=. --python_out=. --pyi_out=. --grpc_python_out=. generator_provider.proto
    ```

    This generates `generator_provider_pb2.py` (message definitions),
    `generator_provider_pb2.pyi` (type stubs), and `generator_provider_pb2_grpc.py` (service
    stubs).

=== "Go"

    The `.proto` file does not declare a `go_package` option, so supply one with `M`. With
    `protoc-gen-go` and `protoc-gen-go-grpc` installed and an existing `pb` directory:

    ```shell
    protoc --proto_path=. --go_out=pb --go_opt=paths=source_relative --go_opt=Mgenerator_provider.proto=example.com/provider/pb --go-grpc_out=pb --go-grpc_opt=paths=source_relative --go-grpc_opt=Mgenerator_provider.proto=example.com/provider/pb generator_provider.proto
    ```

## Channel configuration and authentication

Channel credentials must match the server's `server.grpc.auth.mode` setting. See
[Authenticating providers](../../server-usage/server-configuration.md#authenticating-providers)
for server-side configuration.

=== "none"

    ```python
    channel = grpc.aio.insecure_channel("127.0.0.1:50051")
    ```

=== "token"

    Every RPC must include the `authorization: Bearer <token>` metadata header. Attach call
    credentials directly to the channel so all control and bridge RPCs include it
    automatically:

    ```python
    channel = grpc.aio.secure_channel(
        "c2.example.com:50051",
        grpc.composite_channel_credentials(
            grpc.ssl_channel_credentials(root_certificates=server_ca),
            grpc.access_token_call_credentials(token),
        ),
    )
    ```

=== "mtls"

    Present a client certificate signed by the server's `server.grpc.ssl.client_ca_file`:

    ```python
    channel = grpc.aio.secure_channel(
        "c2.example.com:50051",
        grpc.ssl_channel_credentials(
            root_certificates=server_ca,
            private_key=provider_key,
            certificate_chain=provider_certificate,
        ),
    )
    ```

`server_ca`, `provider_key`, and `provider_certificate` are raw PEM-encoded `bytes`. The
server certificate must cover the hostname or IP address used to connect.

All three services (`ProviderControl`, `GeneratorBridge`, and `ListenerBridge`) can share a
single gRPC channel. HTTP/2 multiplexes each RPC on its own stream over the same connection,
so payload uploads and task relays do not block control events.

## Session handshake and versioning

Open a `ProviderControl.Connect` bidirectional stream and send `ProviderHello` as the first
`ProviderEvent`:

| Field              | Description |
|--------------------|-------------|
| `provider_name`    | Display name shown to operators. Does not need to be unique. |
| `protocol_version` | Protocol version in `<major>.<minor>` format. Currently `"1.0"`. |

The server responds with a `ServerCommand` containing `Welcome`:

| Field                       | Description |
|-----------------------------|-------------|
| `session_id`                | Unique identifier for this connection. Required by `UploadPayloadHeader`. |
| `heartbeat_timeout_seconds` | Maximum idle interval allowed between incoming `ProviderEvent` messages. |

### Protocol versioning

`protocol_version` uses `<major>.<minor>` versioning:

- The server rejects a mismatched major version with `FAILED_PRECONDITION`.
- The server accepts any minor version with the same major version, but terminates the
  session with `UNIMPLEMENTED` if it receives an unrecognized or empty `ProviderEvent`.
- Providers should ignore unrecognized `ServerCommand` payloads so they remain compatible
  with newer server minor versions.

## Heartbeats and concurrency

The server terminates the `Connect` stream with `DEADLINE_EXCEEDED` if no `ProviderEvent`
arrives within `heartbeat_timeout_seconds`. Any event on the `Connect` stream resets the
timer, whereas RPCs on `GeneratorBridge` and `ListenerBridge` do not. Send a `Heartbeat`
periodically (for example, every `heartbeat_timeout_seconds / 3`) to keep the session alive
while idle.

Keep the `Connect` read loop non-blocking:

- Run builds, listener accept loops, and bridge RPCs in background tasks or threads so
  subsequent commands such as `CancelBuild` or `StopListener` are processed immediately.
- Serialize writes to the `Connect` stream (for example, with an `asyncio.Lock`), since gRPC
  streams allow only one in-flight write at a time.

## Disconnection and reconnection

To disconnect cleanly, close the client side of the `Connect` stream. The server completes
the RPC with status `OK`. On either a clean disconnect or an unexpected connection drop, the
server:

- Unregisters all agent templates and listener templates registered by the session.
- Marks all active builds and listeners owned by the session as `ERRORED` with the message
  `"The remote provider disconnected."`.
- Retains existing generator, listener, and agent records.

When a session drops, the provider should cancel and clean up all local builds and listeners
immediately, because their `build_id` and `run_id` identifiers are no longer valid.

After reconnecting, register all templates again. Existing generators and listeners rebind to
their template by `label`. If a template's option definitions have changed, starting an
existing generator or listener fails until the operator updates its parameters to match the
new schema.

## Verifying connectivity with `grpcurl`

The server does not expose gRPC reflection, so point
[`grpcurl`](https://github.com/fullstorydev/grpcurl) directly at the `.proto` file. From the
repository root against a local server running with `--grpc`:

```bash
(
  echo '{"hello": {"provider_name": "grpcurl", "protocol_version": "1.0"}}'
  echo '{"register_listener_template": {"request_id": "1", "label": "bad label", "listener_type": "x"}}'
  sleep 5
) | grpcurl -plaintext \
    -import-path proto/consortium/provider/v1 -proto generator_provider.proto \
    -d @ 127.0.0.1:50051 consortium.provider.v1.ProviderControl/Connect
```

The server returns `Welcome`, followed by a `RegistrationResult` rejecting the invalid
template label:

```json title="Output"
{
  "welcome": {
    "sessionId": "d45769b7-5cdc-4d6a-ac3e-edcdb3c6ea69",
    "heartbeatTimeoutSeconds": 30
  }
}
{
  "registrationResult": {
    "requestId": "1",
    "errorMessage": "Failed to register the listener template 'bad label'. A label may contain only ASCII letters, digits, '.', '_' and '-', and must start and end with a letter or digit."
  }
}
```

`accepted` is omitted in the JSON output because protobuf3 elides fields set to their
default value (`false`).

## Base Python provider

The following reusable base class handles channel setup, authentication, the initial
handshake, heartbeats, write serialization, and reconnection. The complete examples in
[Building Agents](building-agents.md) and [Running Listeners](running-listeners.md) build on
this module.

```python title="provider.py"
import asyncio
import os
import sys

import generator_provider_pb2 as pb2
import generator_provider_pb2_grpc as pb2_grpc
import grpc


def open_channel(address: str) -> grpc.aio.Channel:
    ca_file = os.environ.get("PROVIDER_CA_FILE")
    if ca_file is None:  # (1)
        return grpc.aio.insecure_channel(address)
    with open(ca_file, "rb") as file:
        credentials = grpc.ssl_channel_credentials(root_certificates=file.read())
    return grpc.aio.secure_channel(
        address,
        grpc.composite_channel_credentials(  # (2)
            credentials,
            grpc.access_token_call_credentials(os.environ["PROVIDER_TOKEN"]),
        ),
    )


class Provider:
    name = "example-provider"

    def __init__(self, channel: grpc.aio.Channel):
        self.channel = channel
        self.stream = pb2_grpc.ProviderControlStub(channel).Connect()
        self.write_lock = asyncio.Lock()
        self.session_id = ""

    async def send(self, **event) -> None:
        async with self.write_lock:  # (3)
            await self.stream.write(pb2.ProviderEvent(**event))

    async def run(self) -> None:
        await self.send(
            hello=pb2.ProviderHello(provider_name=self.name, protocol_version="1.0")
        )
        async with asyncio.TaskGroup() as tasks:  # (4)
            async for command in self.stream:
                match command.WhichOneof("payload"):
                    case "welcome":
                        self.session_id = command.welcome.session_id
                        timeout = command.welcome.heartbeat_timeout_seconds
                        tasks.create_task(self.send_heartbeats(every=timeout / 3))
                        await self.register()
                    case "registration_result":
                        result = command.registration_result
                        outcome = "accepted" if result.accepted else "refused"
                        print(result.request_id, outcome, result.error_message)
                    case None:  # (5)
                        pass
                    case kind:
                        await self.handle(kind, getattr(command, kind), tasks)
            raise ConnectionError("The server closed the connection.")

    async def send_heartbeats(self, every: float) -> None:
        while True:
            await asyncio.sleep(every)
            await self.send(heartbeat=pb2.Heartbeat())

    async def register(self) -> None:
        """Registers templates after Welcome. Called once per session."""

    async def handle(self, kind: str, command, tasks: asyncio.TaskGroup) -> None:
        """Dispatches build and listener commands."""


async def serve(provider_type: type[Provider], address: str) -> None:
    while True:
        try:
            async with open_channel(address) as channel:
                await provider_type(channel).run()
        except* (grpc.aio.AioRpcError, ConnectionError) as errors:
            print("disconnected:", *errors.exceptions)
        await asyncio.sleep(1)


if __name__ == "__main__":
    asyncio.run(serve(Provider, sys.argv[1]))
```

1. Uses an insecure channel for local loopback development when `PROVIDER_CA_FILE` is unset.
   When set, enables TLS and authenticates with `PROVIDER_TOKEN`.
2. Attaches bearer token credentials to every RPC issued on the channel.
3. Serializes concurrent writes from background tasks and the heartbeat loop.
4. Cancels all session-scoped background tasks automatically if the stream terminates.
5. Ignores commands from newer protocol minor versions that are unknown to this client.

Run the base provider directly to verify that it appears in `remote_provider list`:

```shell
python provider.py 127.0.0.1:50051
```

!!! note
    When the server rejects a bearer token during `Connect`, `grpcio` can occasionally
    report `INTERNAL` instead of `UNAUTHENTICATED` if the server closes the stream before
    the client finishes sending `ProviderHello`.
