# Tutorials Overview

Each tutorial starts from something you want done in an operation and builds one working
extension that does it. Along the way you see how several
[services](../../reference/services/services-overview.md) work together, which the
reference pages describe one at a time.

## Pick a tutorial

| Tutorial | You build | What it does |
|---|---|---|
| [Survey every new agent](survey-every-new-agent.md) | An event hook | Runs a command on each agent as it connects and saves the answer |
| [Set up an operation in one step](set-up-an-operation-in-one-step.md) | A plugin | Starts a listener, builds a payload and hosts it for download |
| [Collect files and credentials](collect-files-and-credentials.md) | An agent capability | Runs an uploaded tool, keeps its output file and stores the credentials it found |
| [Build a live status page](build-a-live-status-page.md) | A plugin | Serves a web page of agents and recent results to users with the right permission |
| [Give every agent its own key](give-every-agent-its-own-key.md) | A listener and an agent generator | Encrypts each agent's traffic with a separate key, so one captured agent does not expose the others |

Start with the first one if you are new to services: it covers tasking an agent and
reading the result, which most extensions need. After that, take them in
any order. None of them needs code from another.

## The services in each tutorial

| Tutorial | Services |
|---|---|
| Survey every new agent | [`agents`](../../reference/services/agents-service-reference.md), [`tasks`](../../reference/services/tasks-service-reference.md), [`extension_database`](../../reference/services/extension-database-service-reference.md) |
| Set up an operation in one step | [`listener_templates`](../../reference/services/listener-templates-service-reference.md), [`listeners`](../../reference/services/listeners-service-reference.md), [`agent_templates`](../../reference/services/agent-templates-service-reference.md), [`agent_generators`](../../reference/services/agent-generators-service-reference.md), [`payloads`](../../reference/services/payloads-service-reference.md), [`staging`](../../reference/services/staging-service-reference.md), [`events`](../../reference/services/events-service-reference.md) |
| Collect files and credentials | [`agent_file_manager`](../../reference/services/agent-file-manager-service-reference.md), [`credentials`](../../reference/services/credentials-service-reference.md) |
| Build a live status page | [`extension_app`](../../reference/services/extension-app-service-reference.md), [`events`](../../reference/services/events-service-reference.md), [`agents`](../../reference/services/agents-service-reference.md), [`tasks`](../../reference/services/tasks-service-reference.md) |
| Give every agent its own key | `encryption`, [`connected_agents`](../../reference/services/connected-agents-service-reference.md), [`agent_templates_payloads`](../../reference/services/agent-templates-payloads-service-reference.md) |

To look up a service by what you want to do, see
[Working with Services](../working-with-services.md).

## Before you start

You need:

- A server you can restart, and a client connected to it. The
  [Quick Start](../../getting-started/quick-start.md) sets up both.
- An agent to test with. [Set up a listener](../../client-usage/listeners/setting-up-listeners.md),
  then [build an agent](../../client-usage/agent-generators/setting-up-agent-generators.md)
  that connects to it.
- The basics of how an extension is laid out and identified, from the
  [Framework API Overview](../framework-api-overview.md).

The tutorials explain the services, not every part of an extension. For the full
lifecycle of the type you are building, see its own guide:
[plugins](../plugins/plugins-overview.md),
[event hooks](../event-hooks/event-hooks-overview.md),
[listeners](../listeners/listeners-overview.md) or
[agents](../agents/agents-overview.md).
