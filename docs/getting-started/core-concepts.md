# Core Concepts

How Consortium's pieces fit together, and what each term means across the docs.

## The big picture

![Consortium architecture diagram, from top to bottom. Clients and harnesses: REPL clients, the Python client and the agentic harness connect to the Consortium server over its API, and AI harnesses connect over MCP. The Consortium server holds the REST and WebSocket API, the MCP server (mounted by a plugin), the core and framework, storage, extensions and the gRPC server. Operations: generators, agent handlers and listeners run locally, and remote providers run generators and listeners over gRPC. Generators build agents, agent handlers task them, and listeners exchange C2 traffic with them. Agents and implants: the built-in Python and Golang Eula agents, and custom agents in any language.](../assets/architecture_light.svg#only-light){ .diagram-zoomable }
![Consortium architecture diagram, from top to bottom. Clients and harnesses: REPL clients, the Python client and the agentic harness connect to the Consortium server over its API, and AI harnesses connect over MCP. The Consortium server holds the REST and WebSocket API, the MCP server (mounted by a plugin), the core and framework, storage, extensions and the gRPC server. Operations: generators, agent handlers and listeners run locally, and remote providers run generators and listeners over gRPC. Generators build agents, agent handlers task them, and listeners exchange C2 traffic with them. Agents and implants: the built-in Python and Golang Eula agents, and custom agents in any language.](../assets/architecture_dark.svg#only-dark){ .diagram-zoomable }

*Click the diagram to zoom and pan.*

Read top to bottom: [**clients and harnesses**](#ways-to-connect) drive the
[**Consortium server**](#server) over its APIs, the server hosts core services,
[storage](#server), and [**extensions**](#extensions), and [**operations**](#operating)
(in-process or via [**remote providers**](#remote-providers) over gRPC) build, task,
and communicate with **agents**.

!!! note "Two uses of 'agent' in the diagram"
    - **Local Agents** (under **Extensions**) are **agent profiles**: server-side
      extensions that build payloads.
    - **Agents / Implants** (at the bottom) are running agents that have checked in through a
      listener and can be tasked.

## How the parts follow each other

Two workflows meet when an agent checks in:

- **Listener path:** `Listener template → Listener`

    Configure a [listener template](../client-usage/listeners/setting-up-listeners.md) to
    create and start a **listener** that accepts agent connections.

- **Agent path:** `Agent template → Agent generator → Payload → Connected agent → Task → Result`

    Configure an [agent template](../client-usage/agent-generators/setting-up-agent-generators.md)
    to create an **agent generator**, run it to build a **payload**, and run that payload on
    a target. When it checks in through a compatible listener it becomes a **connected
    agent** that you send **tasks** to for **results** (or live I/O over **channels**).

## Ways to connect

| Term | What it is | Docs |
|---|---|---|
| **REPL client** | Interactive terminal (`consortium client`) split into context-specific interpreters (Home, Listeners, Generators, Agents, Interact Agent). | [Client Usage](../client-usage/client-usage-overview.md) |
| **Client session** | One authenticated connection from the REPL client to a server (REST + Events WebSocket). One client can hold multiple sessions. | [Client Sessions](../client-usage/client-sessions/managing-client-sessions.md) |
| **Agentic harness** | Prototype terminal UI (`consortium harness`) pairing an LLM with server and workspace tools under approval rules and an audit log. | [Harness Usage](../harness-usage/harness-usage-overview.md) |
| **Python client** | Standalone typed async client (`consortium.api`) wrapping REST, Events, and Channels. Used by both the REPL client and harness. | [Python Client](../server-api/python-client/python-client-overview.md) |
| **REST API** | Primary HTTP request/response API over server services, authenticated with Bearer tokens from `/api/login` and documented via OpenAPI. | [Server API](../server-api/server-api-overview.md) |
| **Events WebSocket** | Server-push stream at `/api/ws/events` delivering real-time JSON events after single-use ticket authentication. | [Events API](../server-api/events-websockets-api/events-websocket-api-overview.md) |
| **Channels WebSocket** | Stream at `/api/ws/channels/{channel_id}` for attaching to live task output or interactive input. | [Channels API](../server-api/channels-websocket-api/channels-websocket-api-overview.md) |
| **MCP** | Built-in `consortium_mcp` plugin exposing REST operations as MCP tools over Streamable HTTP at `/mcp/`. Disabled by default. | [MCP Plugin](../built-in-extensions/plugins/consortium-mcp.md) |

## Server

| Term | What it is | Docs |
|---|---|---|
| **User accounts** | Login credentials stored with Argon2id hashes in the SQL database. Each account holds one role. | [User Accounts](../server-usage/user-accounts.md) |
| **Roles & permissions** | Fine-grained API permissions grouped into editable roles. New databases start with `ADMIN`, `OPERATOR`, and `SPECTATOR`. | [Roles & Permissions](../server-usage/roles-and-permissions.md) |
| **Live events** | Notifications emitted on state changes (check-ins, task updates, new payloads), consumed by WebSocket clients and event hooks. | [Events API](../server-api/events-websockets-api/events-websocket-api-overview.md) |
| **Database** | SQL persistence for accounts, roles, tasks, stages, credentials, encryption keys, and extension data: SQLite by default, PostgreSQL under Docker Compose, or in-memory. | [Server Config](../server-usage/server-configuration.md) |

## Extensions

Runtime functionality is loaded from self-contained projects under `consortium/extensions/`,
each with a `manifest.json`. See [Framework API Overview](../framework-api/framework-api-overview.md).

### The five types

| Type | What it does | Docs |
|---|---|---|
| **Listener** | Network server that speaks a transport protocol, accepts check-ins, and relays tasks and results. | [Listeners](../framework-api/listeners/listeners-overview.md) |
| **Agent** | Build definition (template, generator, build steps) that produces deployable payloads. | [Agents](../framework-api/agents/agents-overview.md) |
| **Agent handler** | Owns an agent type and defines its capabilities, or shares reusable capabilities with other handlers. | [AgentHandler](../framework-api/agents/building-an-agent-profile/agent-handler.md) |
| **Plugin** | One-shot or long-running background task running alongside the server. | [Plugins](../framework-api/plugins/plugins-overview.md) |
| **Event hook** | Reacts to subscribed framework events as they fire. Distinct from [agent hooks](../framework-api/agents/building-an-agent-profile/agent-hooks.md), which belong to an agent handler. | [Event Hooks](../framework-api/event-hooks/event-hooks-overview.md) |

### Profile, template, and instance

| Term | What it means |
|---|---|
| **Profile** | A listener or agent extension made of cooperating classes loaded as a unit. |
| **Template** | The reusable option schema and factory exposed by a profile ([listeners](../client-usage/listeners/setting-up-listeners.md), [generators](../client-usage/agent-generators/setting-up-agent-generators.md)). |
| **Instance** | A concrete listener or agent generator created from a template with specific option values. |

### Label, name, and ID

| Identifier | Example | Scope |
|---|---|---|
| **Label** | `consortium.plugins.agent_report` | Stable reverse-DNS ID set by the author for persistence and dependencies. |
| **Name** | `Agent Report Plugin` | Editable display text shown in the client and logs. |
| **ID** | `f47ac10b-...` | Ephemeral UUID assigned by the framework to one live instance. |

See [Identity: labels, names, and IDs](../framework-api/framework-api-overview.md#identity-labels-names-and-ids).

## Operating

| Term | What it is | Docs |
|---|---|---|
| **Agent type** | Name owned by an agent handler (such as `eula_multi`) matching agents to their capabilities. Multiple profiles can share one type. | [AgentHandler](../framework-api/agents/building-an-agent-profile/agent-handler.md) |
| **Capability** | A single command an agent can run, defined as a `BaseAgentCapability` subclass with typed options. | [Capabilities](../framework-api/agents/building-an-agent-profile/agent-capabilities.md) |
| **Task** | A queued capability invocation on a connected agent, moving from queued to running to a terminal state with its result. | [Tasking Agents](../client-usage/agents/tasking-agents.md) |
| **Channel** | Typed message queue (`TEXT`, `JSON`, `BINARY`, `TERMINAL`) streaming live output or interactive input between a capability and one client. | [Channels](../client-usage/agents/attaching-to-channels.md) |
| **Credential** | Harvested secret stored on the server with its sightings, managed with the client's `credential` command. | [Client Usage](../client-usage/client-usage-overview.md#commands-and-help) |

## Files

Assets, artifacts, and payloads are the three shared **repository resources**. A stage is
a separate delivery record pointing at a payload or asset.

| Term | What it is | Docs |
|---|---|---|
| **Asset** | File or directory uploaded to the server by an operator. | [Assets](../client-usage/resource-management/managing-assets.md) |
| **Artifact** | File produced or collected by an agent and stored on the server. | [Artifacts](../client-usage/resource-management/managing-artifacts.md) |
| **Payload** | Deployable output produced by an agent generator. | [Payloads](../client-usage/resource-management/managing-payloads.md) |
| **Stage** | Hosted delivery record backed by a payload or asset, with key, listener, and download-limit rules. | [Stages](../client-usage/resource-management/managing-stages.md), [Staging](../framework-api/agents/staging.md) |

## Remote providers

Disabled by default. When enabled, external programs in any language with gRPC support can
extend the server out-of-process. See
[Remote Providers gRPC API](../server-api/remote-providers-api/remote-providers-grpc-api-overview.md).

| Term | What it is |
|---|---|
| **Remote provider** | External process connecting to the server over gRPC to register agent or listener templates usable through the normal client and REST workflows. |
| **Remote listener** | Listener hosted by a provider on another machine that accepts agent traffic over any protocol and relays it over gRPC. |
| **Remote generator** | Generator hosted by a provider (for example, on a separate build toolchain) that builds payloads and uploads them to the server. |
