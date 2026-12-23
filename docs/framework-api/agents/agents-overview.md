# Agents Overview

An agent profile defines everything the framework needs to generate an agent payload and
handle its commands once deployed. A profile is made up of five cooperating classes that
cover two distinct concerns: how to **build** the agent (the template, generator, and
build steps), and what the agent can **do** once running (the agent type and its
capabilities).

## Agent profile components

| Class                     | Base                          | Role                                                                                                 |
|---------------------------|-------------------------------|------------------------------------------------------------------------------------------------------|
| `AgentType`               | `BaseAgentType`               | Names the agent family; groups all its executable capabilities                                       |
| `AgentCapability`         | `BaseAgentCapability`         | A single command the agent can execute                                                               |
| `AgentTemplate`           | `BaseAgentTemplate`           | Configuration schema and factory; creates `AgentGenerator` instances                                 |
| `AgentGenerator`          | `BaseAgentGenerator`          | Orchestrates a pipeline of `AgentGeneratorBuildStep` classes to produce the deployable agent payload |
| `AgentGeneratorBuildStep` | `BaseAgentGeneratorBuildStep` | One discrete stage in the build pipeline                                                             |

The template links everything together:

```python
class AgentTemplate(BaseAgentTemplate):
    ...
    agent_generator = AgentGenerator  # class that builds the payload
    agent_type = AgentType  # capabilities the generated agent exposes
    compatible_listener_types = {"tcp_json"}  # listener types it can connect through
```

### How the pieces relate

```mermaid
flowchart LR
    subgraph Profile["Agent profile"]
        Template["AgentTemplate"]
        Generator["AgentGenerator"]
        Steps["AgentGeneratorBuildStep(s)"]
        Type["AgentType"]
        Capability["AgentCapability"]

        Template -->|"creates generator runs"| Generator
        Generator -->|"runs sequentially"| Steps
        Template -->|"selects the agent family"| Type
        Type -->|"groups and dispatches"| Capability
    end

    Generator -->|"builds"| Payload["Generated payload"]
    Payload -->|"identifies at registration"| Agent["Connected agent"]
    Capability -->|"sends tasks to and receives results from"| Agent
```

`AgentTemplate` is the profile's composition point: it defines how to build an agent and
which commands the resulting agent type supports. A generator run produces a payload;
when that payload connects, the framework resolves it to the profile's agent type and
uses that type's capabilities to dispatch tasks.

## How agent and listener profiles are linked

`compatible_listener_types` on the agent template is a set of listener type `name`
strings. `C2TypesService` reads this set across loaded agent profiles to resolve
compatibility between listener types and agent types, for example powering
`ListenerType.registered_compatible_agent_types` on listeners and listener templates
returned by the server.

Creating an agent generator from an `AgentTemplate` does not select a listener or
validate listener-type compatibility; the operator supplies the template's configuration
options (such as remote host, port, and transport paths) directly.

```python
# Listener type (from listener profile)
class ListenerType(BaseListenerType):
    name = "tcp_json"


# Agent template (from agent profile) -- links to the listener type by name
class AgentTemplate(BaseAgentTemplate):
    compatible_listener_types = {"tcp_json"}
```

## Project structure

!!! tip "Scaffold it instead"

    Rather than creating these files by hand, you can generate a ready-to-edit agent
    profile (directory, `manifest.json`, and commented `agent_type.py`,
    `agent_generator.py`, and `agent_template.py` files) with
    `consortium extension create agent <name>` (see
    [Managing Extensions](../../cli-usage/managing-extensions.md#creating-an-extension)). This
    section is still worth reading to understand what the generated files do.

Each agent profile lives in its own directory under `consortium/extensions/agents/`:

```
consortium/extensions/agents/my_agent/
├── manifest.json
├── agent_type.py      (declares capabilities and the AgentType)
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

The entry point class must be named `AgentTemplate` by convention. Capabilities are
typically declared in the same file as `AgentType` or in a dedicated
`agent_capabilities/` subdirectory.

## Capability dispatch

When an operator tasks an agent with a command, the framework resolves the capability
by matching the task's `command` field against `AgentType.agent_capabilities` (a
name-keyed dict after class definition). The matching `BaseAgentCapability` subclass is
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

Each build step calls `self.services.agent_templates_payloads_service` to store build artifacts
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
        await self.services.agent_templates_payloads_service.create_payload_file(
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
(`python/` and `golang/`, sharing `eula/agent_type.py` and `eula/agent_capabilities/`)
are the canonical reference implementations. Together they demonstrate:

- Multiple `BaseAgentCapability` subclasses, from simple default request-response
  capabilities to custom `on_launch()` validation/argument stripping and multi-message
  `on_execute()` handlers for streaming file downloads and uploads
- A single-step Python generator (`eula/python/agent_generator.py`) that renders a
  source template and outputs a script, base64-encoded `exec(...)` oneliner, or
  PyInstaller executable
- `on_started()` on the generator to pre-validate that required tools are present
- `AgentGeneratorStartError` to abort a build before steps execute
