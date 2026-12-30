# Core Concepts

This page introduces the main pieces of Consortium, how they fit together, and the terms
used across the rest of the documentation.

## The big picture

![Consortium architecture diagram showing four ways to connect at the top (REPL client, agentic harness, Python client, and your own tools) connecting to the Consortium server over REST, WebSocket, and gRPC. Inside the server are core services (access control, live events, repositories, and database) and five extension types (listeners, agents, agent handlers, plugins, and event hooks). At the bottom, connected agents written in any language reach listeners or remote providers over any protocol, and remote providers connect to the server over gRPC.](../assets/architecture_light.svg#only-light)
![Consortium architecture diagram showing four ways to connect at the top (REPL client, agentic harness, Python client, and your own tools) connecting to the Consortium server over REST, WebSocket, and gRPC. Inside the server are core services (access control, live events, repositories, and database) and five extension types (listeners, agents, agent handlers, plugins, and event hooks). At the bottom, connected agents written in any language reach listeners or remote providers over any protocol, and remote providers connect to the server over gRPC.](../assets/architecture_dark.svg#only-dark)

Operators and tools sit at the top and talk to the **Consortium server** over its HTTP
REST and WebSocket APIs. Inside the server, core services handle access control, live
events, shared file repositories, and persistence, while five types of **extensions**
provide protocols, builds, capabilities, background services, and event reactions. At the
bottom, **connected agents** communicate with listeners over whatever protocol a listener
implements, and optional **remote providers** can run listeners or agent generators on
other hosts over gRPC.

!!! note "Two uses of \"agent\" in the diagram"
    The diagram uses the word in two places that refer to different things:

    - The **Agents** tile inside **Extensions** is an **agent profile**, the server-side
      extension that defines how to build payloads.
    - **Connected agents** at the bottom are the running agents that have checked in to
      the server through a listener and can be tasked.

## How the parts follow each other

The diagram shows what talks to what, not the order you use them in. A typical operation
moves along two paths that meet when an agent checks in:

1. **Listener template → listener.** A loaded listener profile provides a
   [listener template](../client-usage/listeners/setting-up-listeners.md). You configure
   its options to create a **listener**, then start it so it accepts connections from
   agents.
2. **Agent template → agent generator → payload → connected agent → task → result.** A
   loaded agent profile provides an
   [agent template](../client-usage/agent-generators/setting-up-agent-generators.md). You
   configure its options to create an **agent generator**, run it to build a **payload**,
   and deliver that payload to a target. When the payload runs and connects back through
   a compatible listener, it registers as a **connected agent**. You queue **tasks**
   against the agent's capabilities, and the agent returns **results** (or streams live
   I/O over **channels**).

## Ways to connect

- **REPL client:** An interactive terminal client (`consortium client`) organized into
  context-specific interpreters (Home, Listeners, Generators, Agents, and Interact Agent)
  for driving one or more servers. See
  [Client Usage Overview](../client-usage/client-usage-overview.md).
- **Client session:** A single authenticated connection from the REPL client to a server,
  owning its own REST and Events WebSocket connections. One client can hold several
  sessions and switch between them. See
  [Managing Client Sessions](../client-usage/client-sessions/managing-client-sessions.md).
- **Agentic harness:** A prototype terminal interface (`consortium harness`) that pairs
  an LLM with server and workspace tools under configurable approval rules and an audit
  log. See [Harness Usage Overview](../harness-usage/harness-usage-overview.md).
- **Python client (`consortium.api`):** A standalone typed async Python package wrapping
  the REST, Events WebSocket, and Channels WebSocket APIs. Both the REPL client and the
  harness are built on it. See
  [Python Client](../server-api/python-client/python-client-overview.md).
- **REST API:** The primary request/response HTTP interface over the server's services,
  authenticated with Bearer tokens from `/api/login` and documented via OpenAPI. See
  [Server API Overview](../server-api/server-api-overview.md) and
  [REST API Overview](../server-api/rest-api/rest-api-overview.md).
- **Events WebSocket API:** A server-push WebSocket at `/api/ws/events` that delivers
  framework events as JSON in real time after authenticating with a single-use ticket.
  See [Events WebSocket API Overview](../server-api/events-websockets-api/events-websocket-api-overview.md).
- **Channels WebSocket API:** A WebSocket at `/api/ws/channels/{channel_id}` for
  attaching to an open channel and streaming live task output or interactive input. See
  [Channels WebSocket API Overview](../server-api/channels-websocket-api/channels-websocket-api-overview.md).
- **MCP (Model Context Protocol):** The built-in `consortium_mcp` plugin exposes REST API
  operations as MCP tools over Streamable HTTP at `/mcp/`. It is disabled by default. See
  [Consortium MCP Plugin](../built-in-extensions/plugins/consortium-mcp.md).

## Server

- **User accounts:** Credentials stored in the server's SQL database with Argon2id
  password hashes, used to log in to the REST and WebSocket APIs. Each account is
  assigned a role. See [User Accounts](../server-usage/user-accounts.md).
- **Roles and permissions:** Every account holds a role that grants a set of fine-grained
  permissions controlling individual API actions. A new database starts with `ADMIN`,
  `OPERATOR`, and `SPECTATOR`, which can be edited or replaced. See
  [Roles and Permissions](../server-usage/roles-and-permissions.md).
- **Live events:** Notifications emitted by the server whenever state changes (such as an
  agent checking in, a task completing, or a payload being created). Clients subscribe
  over the Events WebSocket API, and event hooks react to them inside the server. See
  [Events WebSocket API Overview](../server-api/events-websockets-api/events-websocket-api-overview.md).
- **Database:** A SQL database that persists user accounts, roles, and extension data. It
  defaults to persistent SQLite at `data/server/consortium.db`, supports PostgreSQL (used
  by Docker Compose), and can also run in memory for ephemeral sessions. See
  [Server Configuration](../server-usage/server-configuration.md).

## Extensions

Everything operators work with at runtime is loaded from self-contained **extensions**
under `consortium/extensions/`. Each extension has a `manifest.json` declaring its type
and entry point. See [Framework API Overview](../framework-api/framework-api-overview.md).

### The five extension types

- **Listeners:** Network servers that speak a transport protocol, accept agent check-ins,
  deliver queued tasks, and receive results. See
  [Listeners Overview](../framework-api/listeners/listeners-overview.md).
- **Agents (agent profiles):** Build definitions (templates, generators, and build steps)
  that produce deployable agent payloads. See
  [Agents Overview](../framework-api/agents/agents-overview.md).
- **Agent handlers:** Extensions that own an agent type and define the capabilities
  agents of that type can execute, or share reusable capabilities with other handlers.
  See [AgentHandler](../framework-api/agents/building-an-agent-profile/agent-handler.md).
- **Plugins:** One-shot or long-running background tasks that run alongside the server
  independently of individual events or agents. See
  [Plugins Overview](../framework-api/plugins/plugins-overview.md).
- **Event hooks:** Handlers that react to specific framework events as they fire. An
  [agent hook](../framework-api/agents/building-an-agent-profile/agent-hooks.md) is
  different: it belongs to an agent handler and observes agent lifecycle transitions, and
  is not one of the five extension types. See
  [Event Hooks Overview](../framework-api/event-hooks/event-hooks-overview.md).

### Profile, template, and instance

- **Profile:** A listener or agent extension made of cooperating classes loaded as a unit
  (for example, a template plus the listener or generator it produces). See
  [Framework API Overview](../framework-api/framework-api-overview.md#the-five-extension-types).
- **Template:** The reusable schema and factory exposed by a listener profile or agent
  profile, listing the options needed to create an instance. See
  [Setting Up Listeners](../client-usage/listeners/setting-up-listeners.md) and
  [Setting Up Agent Generators](../client-usage/agent-generators/setting-up-agent-generators.md).
- **Instance:** A concrete listener or agent generator created from a template with
  specific option values. You can create and run multiple instances from one template.

### Label, name, and ID

- **Label:** A stable, globally unique reverse-DNS string (such as
  `consortium.plugins.agent_report`) set by the extension author and used for persistence
  and extension dependencies.
- **Name:** Human-readable display text shown in the client and logs. Names are editable
  and not required to be unique.
- **ID:** A framework-assigned UUID identifying one live instance (a listener, generator,
  agent, plugin, or event hook) during the current server session.

See [Identity: labels, names, and IDs](../framework-api/framework-api-overview.md#identity-labels-names-and-ids)
for the full rules.

## Operating

- **Agent type:** A name (such as `eula` or `recon_agent`) owned by an agent handler that
  identifies a family of agents and determines which capabilities they support. Multiple
  agent profiles (for example, Python and Go implementations) can share one agent type.
  See [AgentHandler](../framework-api/agents/building-an-agent-profile/agent-handler.md).
- **Capability:** A single command an agent can execute, defined on its agent handler as
  a `BaseAgentCapability` subclass with typed options. See
  [Agent Capabilities](../framework-api/agents/building-an-agent-profile/agent-capabilities.md).
- **Task:** An invocation of a capability queued for a connected agent. Tasks move from
  queued to running to a terminal state (completed, failed, or cancelled) and carry the
  agent's result. See [Tasking Agents](../client-usage/agents/tasking-agents.md).
- **Channel:** A typed message queue (`TEXT`, `JSON`, `BINARY`, or `TERMINAL`) between
  server-side code such as a running capability and one attached client, carrying live
  output, interactive input, or both. See
  [Attaching to Channels](../client-usage/agents/attaching-to-channels.md).

## Files

Assets, artifacts, and payloads are the three **repository resources**, stored on the
server and shared across operators. A stage is a separate delivery record that points at
a payload or an asset.

- **Asset:** A file or directory uploaded to the server by an operator (for example, a
  tool or script to send to a target). See
  [Managing Assets](../client-usage/resource-management/managing-assets.md).
- **Artifact:** A file produced or collected by an agent during operations and stored on
  the server. See
  [Managing Artifacts](../client-usage/resource-management/managing-artifacts.md).
- **Payload:** The deployable output produced by running an agent generator, ready to be
  downloaded or staged for delivery. See
  [Managing Payloads](../client-usage/resource-management/managing-payloads.md).
- **Stage:** A server-managed delivery record backed by an existing payload or asset,
  with rules such as an opaque key, allowed listeners, and a download limit. Listeners
  with staging enabled, capabilities, and hooks can serve stages to stagers. See
  [Managing Stages](../client-usage/resource-management/managing-stages.md) and
  [Staging](../framework-api/agents/staging.md).

## Remote providers

The Remote Providers gRPC API is disabled by default. When enabled, external programs in
any language with gRPC support can extend the server from outside the Python process. See
[Remote Providers gRPC API Overview](../server-api/remote-providers-api/remote-providers-grpc-api-overview.md).

- **Remote provider:** An external process that initiates a gRPC connection to the server
  and registers agent templates, listener templates, or both. Operators use those
  templates through the same client and REST workflows as in-process extensions.
- **Remote listener:** A listener run by a remote provider on another host that accepts
  agent traffic over any protocol and relays registration, tasks, results, and stage
  downloads back to the server over gRPC.
- **Remote generator:** An agent generator run by a remote provider (for example, on a
  separate build machine or in another toolchain) that builds payloads on request and
  uploads them to the server.
