# Remote Providers gRPC API Overview

The Remote Providers gRPC API allows external programs, written in any language with gRPC
support, to act as remote agent generators, remote listeners, or both. Remote providers
register templates with the Consortium server, and operators interact with those templates
through the same client and REST workflows used for in-process
[extensions](../../framework-api/framework-api-overview.md).

Use a remote provider instead of an in-process extension when:

- The generator or listener is written in a language other than Python.
- Building agents requires an external build machine or specialized toolchain.
- Listeners must run on a separate host from the Consortium server.

## Capabilities

A remote provider supports two independent capabilities. A single provider process can
register agent templates, listener templates, or both:

- **Remote agent generators** register agent templates (`RegisterAgentTemplate`), build agent
  payloads when an operator starts a generator (`StartAgentGenerator`), and upload them
  to the server through `AgentGeneratorBridge`.
- **Remote listeners** register listener templates (`RegisterListenerTemplate`), accept
  incoming agent connections using any transport protocol when an operator starts a listener
  (`StartListener`), and relay agent registration, task messages, task outputs, and stage
  downloads through `ListenerBridge`.

## Architecture

Providers always initiate outbound gRPC connections to the server. Remote generator
providers communicate only with the server to receive build requests and upload payloads.
Remote listener providers also accept network traffic from agents and relay agent protocol
messages to the server so that agents do not connect to the server directly.

```mermaid
flowchart TB
    Operator["Operator (Client or REST API)"]
    subgraph Server["Consortium Server"]
        REST["REST API (port 9999)"]
        Core["Core Services (Templates, Generators, Listeners, Agents)"]
        GRPC["gRPC Server (port 50051)"]
        REST --> Core
        Core <--> GRPC
    end
    GeneratorProvider["Remote Generator Provider (Build Toolchain)"]
    ListenerProvider["Remote Listener Provider (Network Listener)"]
    Agent["Agent"]

    Operator -->|"HTTP / HTTPS"| REST
    GeneratorProvider <-->|"gRPC: ProviderControl, AgentGeneratorBridge"| GRPC
    ListenerProvider <-->|"gRPC: ProviderControl, ListenerBridge"| GRPC
    ListenerProvider <-->|"Custom transport protocol"| Agent
```

The diagram shows the two roles as separate processes for clarity, though one provider
process can implement both over a single gRPC channel.

## gRPC services

The contract is defined in `proto/consortium/provider/v1/provider.proto` under the
package `consortium.provider.v1` and exposes three services:

| Service and method                   | RPC type                | Role      | Purpose                                                                                              |
|--------------------------------------|-------------------------|-----------|------------------------------------------------------------------------------------------------------|
| `ProviderControl.Connect`            | Bidirectional streaming | Both      | Persistent control session for handshake, heartbeats, template registration, and lifecycle commands. |
| `AgentGeneratorBridge.UploadPayload` | Client-streaming        | Generator | Uploads the payload produced by a running build.                                                     |
| `ListenerBridge.RegisterAgent`       | Unary                   | Listener  | Registers an agent that connected to a running listener.                                             |
| `ListenerBridge.GetNextTaskMessage`  | Server-streaming        | Listener  | Fetches the next queued task message and optional binary payload for an agent.                       |
| `ListenerBridge.SubmitTaskMessage`   | Client-streaming        | Listener  | Submits task output and optional binary payload from an agent.                                       |
| `ListenerBridge.ConsumeStage`        | Server-streaming        | Listener  | Consumes a registered stage and streams its header and bytes to a listener.                          |

`ProviderControl.Connect` remains open for the lifetime of the provider session. Calls to
`AgentGeneratorBridge` and `ListenerBridge` are short-lived and are accepted only while the
referenced build or listener run is active.

## Session lifecycle

```mermaid
sequenceDiagram
    participant O as Operator
    participant S as Server
    participant P as Provider
    P->>S: Connect: ProviderHello
    S-->>P: Welcome (heartbeat_timeout_seconds)
    P->>S: RegisterAgentTemplate and/or RegisterListenerTemplate
    S-->>P: RegisterAgentTemplateAck and/or RegisterListenerTemplateAck
    loop While idle
        P->>S: Heartbeat
    end
    O->>S: Start generator or listener
    S-->>P: StartAgentGenerator or StartListener
    P->>S: StartAgentGeneratorAck or StartListenerAck
    Note over S,P: AgentGeneratorBridge or ListenerBridge RPCs run during execution
    P->>S: Close stream
    Note over S: Unregisters templates and marks active runs ERRORED
```

## Enabling the gRPC server

The gRPC server is an optional extra and is disabled by default. Install the extra and start
the server with `--grpc`:

```shell
uv sync --all-packages --extra grpc
uv run consortium.py server --grpc
```

By default, the gRPC server binds to `127.0.0.1:50051` without TLS or authentication. Before
binding to a non-loopback address for providers on other hosts, configure
[TLS and provider authentication](../../server-usage/server-configuration.md#authenticating-providers).

## Inspecting connected providers

Operators with the appropriate permissions can inspect connected remote providers and their
registered templates through the client or REST API:

| Interface | List all connected providers    | Inspect one provider and its templates    |
|-----------|---------------------------------|-------------------------------------------|
| Client    | `remote_provider list`          | `remote_provider info <provider_id>`      |
| REST API  | `GET /api/remote-providers` | `GET /api/remote-providers/{provider_id}` |

## Guide structure

1. [Connecting and Sessions](connecting.md): generating stubs, TLS and authentication,
   session handshake, protocol versioning, heartbeats, reconnection, and a reusable Python
   base class.
2. [Registering Templates](registering-templates.md): agent and listener template fields,
   option specifications, and parameter decoding.
3. [Building Agents](building-agents.md): remote generator lifecycle, payload uploads,
   stopping and cancelling builds, and a complete generator provider example.
4. [Running Listeners](running-listeners.md): remote listener lifecycle, `ListenerBridge`
   RPCs, agent protocol encoding, and a complete listener provider example.
5. [Protocol Reference](message-reference.md): control envelopes, identifiers, protobuf
   messages, enums, gRPC status codes, and limits.
