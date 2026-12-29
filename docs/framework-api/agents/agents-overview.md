# Agents Overview

Supporting a new kind of agent covers two distinct concerns, each with its own extension:

- An **agent profile** defines how to **build** the agent: a template, a generator and its
  build steps.
- An **agent handler** defines what the agent can **do** once running: the agent type it
  registers as, and the capabilities it can be tasked with. A handler can also
  [share capabilities without owning a type](building-an-agent-profile/agent-handler.md#sharing-capabilities-without-an-agent-type).

They are separate so that several agent profiles can share one handler.

## Components

| Class                     | Base                          | Role                                                                                                 |
|---------------------------|-------------------------------|------------------------------------------------------------------------------------------------------|
| `AgentHandler`            | `BaseAgentHandler`            | Groups capabilities for an agent type or for other handlers to reuse                                 |
| [Agent hook](building-an-agent-profile/agent-hooks.md) | `BaseAgentHook` | Runs when an agent registers, checks in, deregisters or is deleted |
| `AgentCapability`         | `BaseAgentCapability`         | A single command the agent can execute                                                               |
| `AgentTemplate`           | `BaseAgentTemplate`           | Configuration schema and factory; creates `AgentGenerator` instances                                 |
| `AgentGenerator`          | `BaseAgentGenerator`          | Orchestrates a pipeline of `AgentGeneratorBuildStep` classes to produce the deployable agent payload |
| `AgentGeneratorBuildStep` | `BaseAgentGeneratorBuildStep` | One discrete stage in the build pipeline                                                             |

The template links the two together:

```python
class AgentTemplate(BaseAgentTemplate):
    ...
    agent_generator = AgentGenerator  # class that builds the payload
    agent_type = "recon_agent"  # owned by the agent handler it depends on
    extension_dependencies = {"consortium.handlers.recon_agent"}
    compatible_listener_types = {"tcp_json"}  # listener types it can connect through
```

### How the pieces relate

```mermaid
flowchart TB
    subgraph Profile["Agent profile"]
        Template["AgentTemplate"]
        Generator["AgentGenerator"]
        Steps["AgentGeneratorBuildStep(s)"]

        Template -->|"creates generator runs"| Generator
        Generator -->|"runs sequentially"| Steps
    end

    subgraph HandlerExtension["Agent handler"]
        Handler["AgentHandler"]
        Capability["AgentCapability"]

        Handler -->|"groups and dispatches"| Capability
    end

    Template -->|"names the agent type of"| Handler

    Generator -->|"builds"| Payload["Generated payload"]
    Payload -->|"identifies at registration"| Agent["Connected agent"]
    Capability -->|"sends tasks to and receives results from"| Agent
```

`AgentTemplate` is the profile's composition point: it defines how to build an agent and
names its agent type. A generator run produces a payload that records the agent type. When
that payload connects, the framework finds the agent handler that owns the type and
dispatches tasks to the handler's capabilities.

## How agent and listener profiles are linked

`compatible_listener_types` on the agent template is a set of listener type names. The
server uses it to list the `compatible_agent_templates` of each listener and listener
template it returns.

Creating an agent generator from an `AgentTemplate` does not select a listener or
validate listener-type compatibility; the operator supplies the template's configuration
options (such as remote host, port, and transport paths) directly.

```python
# Listener template (from listener profile)
class ListenerTemplate(BaseListenerTemplate):
    listener_type = "tcp_json"


# Agent template (from agent profile) -- links to the listener type by name
class AgentTemplate(BaseAgentTemplate):
    compatible_listener_types = {"tcp_json"}
```

## Project structure

!!! tip "Scaffold it instead"

    Rather than creating these files by hand, you can generate a ready-to-edit agent
    handler and agent profile with `consortium extension create agent-handler <name>` and
    `consortium extension create agent <name>` (see
    [Managing Extensions](../../cli-usage/managing-extensions.md#creating-an-extension)).
    Given the same name and the default handler label, the profile already uses the
    handler. This section is still worth reading to understand what the generated files do.

The default directory for an agent handler is under `consortium/extensions/handlers/`. See
[AgentHandler](building-an-agent-profile/agent-handler.md#setting-up-the-project-files).
The default directory for an agent profile is under `consortium/extensions/agents/`.

```
consortium/extensions/agents/my_agent/
├── manifest.json
├── agent_template.py  (declares the AgentTemplate)
└── agent_generator.py (declares the AgentGenerator and its build steps)
```

`manifest.json` points the loader at the entry class:

```json
{
  "entry_point": "agent_template:AgentTemplate",
  "enabled": true,
  "type": "agent"
}
```

The entry point class must be named `AgentTemplate` by convention.

## Capability dispatch

When an operator tasks an agent with a command, the framework resolves the capability
by matching the task's `command` field against the `capabilities` of the agent's handler (a
name-keyed dict that includes
[referenced capabilities](building-an-agent-profile/agent-handler.md#reusing-capabilities-from-another-handler)
after the handler loads). The matching `BaseAgentCapability` subclass is
instantiated and its `execute()` method is called. This calls `on_launch()` to prepare
the task message, sends that message to the agent, and then calls `on_execute()` to
await and process the agent's response.

## The generator pipeline

An `AgentGenerator` does not define custom `on_running()` behaviour. Instead it
declares an ordered list of `BaseAgentGeneratorBuildStep` classes. The framework drives
each step in sequence, passing the same `parameters` dict and a shared `environment`
`SimpleNamespace` between all steps. Steps communicate through `self.environment`:

```
AgentGenerator.on_started()
  -> step 1: BuildAgent.build(parameters)   # e.g. write script
  -> step 2: SignPayload.build(parameters)  # e.g. sign the binary
  -> step 3: UploadPayload.build(parameters)
AgentGenerator.on_completed()
```

Each build step calls `self.services.agent_templates_payloads` to store built payloads
for later retrieval via the REST API.

For example, one step can render source and leave it in the shared environment, while a
later step stores that rendered source as the generated payload:

```python
class RenderSource(BaseAgentGeneratorBuildStep):
    name = "Render source"

    async def build(self, parameters: dict) -> None:
        self.environment.rendered_source = (
            f"SERVER = {parameters['remote_host']!r}\n"
            f"PORT = {parameters['remote_port']!r}\n"
        )


class StorePayload(BaseAgentGeneratorBuildStep):
    name = "Store payload"

    async def build(self, parameters: dict) -> None:
        await self.services.agent_templates_payloads.create_file(
            build_parameters=parameters,
            content=self.environment.rendered_source,
            name="agent.py",
        )
```

The environment belongs to one generator run, so it is safe for steps in that run to
share state through it. Do not use it for state that should survive a later generator
run; persist that state through the appropriate service instead.

## Real-world examples

The bundled Eula agent profiles under `consortium/extensions/agents/consortium/eula/`
(`python/` and `golang/`) and their shared handler under
`consortium/extensions/handlers/consortium/eula/` (`agent_handler.py` and
`agent_capabilities/`) are the canonical reference implementations. Together they
demonstrate:

- Multiple `BaseAgentCapability` subclasses, from simple default request-response
  capabilities to custom `on_launch()` validation/argument stripping and multi-message
  `on_execute()` handlers for streaming file downloads and uploads
- A single-step Python generator (`eula/python/agent_generator.py`) that renders a
  source template and outputs a script, base64-encoded `exec(...)` oneliner, or
  PyInstaller executable
- `on_started()` on the generator to pre-validate that required tools are present
- `AgentGeneratorStartError` to abort a build before steps execute
