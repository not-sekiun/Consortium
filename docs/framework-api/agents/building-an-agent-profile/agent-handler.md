# AgentHandler

An agent handler can run the tasks of one type of agent or just
[share capabilities](#sharing-capabilities-without-an-agent-type) with other handlers.
A handler that runs tasks owns the **agent type**, the name agents of that type register
with, and provides the capabilities they can be tasked with. When an
agent registers, the framework finds the loaded handler that owns its agent type and
dispatches the agent's tasks to that handler's capabilities.

A handler is an extension of its own, separate from the agent profiles that build agents.
Several agent profiles can depend on one handler, so agents built in different ways (a
Python script and a Go binary, for example) can speak the same protocol without repeating
its capabilities.

## Setting up the project files

!!! tip "Scaffold it instead"

    `consortium extension create agent-handler <name>` generates a ready-to-edit agent
    handler (see
    [Managing Extensions](../../../cli-usage/managing-extensions.md#creating-an-extension)).

By default, `extension create` places each agent handler under `consortium/extensions/handlers/`.
This example puts the capabilities in a separate module.

```
consortium/extensions/handlers/recon_agent/
├── manifest.json
├── agent_capabilities.py  (declares the capabilities)
└── agent_handler.py       (declares the AgentHandler)
```

`manifest.json` points the loader at the entry class, conventionally named `AgentHandler`.

```json
{
  "entry_point": "agent_handler:AgentHandler",
  "enabled": true,
  "type": "agent-handler"
}
```

## Declaring an agent handler

```python
from consortium.framework.agents import BaseAgentHandler

from .agent_capabilities import (
    DownloadCapability,
    InfoCapability,
    PingCapability,
    ShellCapability,
)


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.recon_agent"
    name = "Recon Agent Handler"
    description = "..."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_type = "recon_agent"
    capabilities = {
        InfoCapability,
        ShellCapability,
        PingCapability,
        DownloadCapability,
    }
```

Besides the [shared metadata](../../framework-api-overview.md#shared-metadata), a handler
declares:

| Attribute      | Type            | Required | Description                                                                                                                          |
|----------------|-----------------|----------|--------------------------------------------------------------------------------------------------------------------------------------|
| `agent_type`   | `str` or `None` | Yes      | The agent type this handler owns, a non-empty name, or `None` for a [handler that only shares capabilities](#sharing-capabilities-without-an-agent-type) |
| `capabilities` | `set`           | No       | The capability classes agents of this type support, and [references](#reusing-capabilities-from-another-handler) to those of other handlers |
| `hooks`        | `list`          | No       | [Agent hook](agent-hooks.md) classes in execution order. Each must have a unique name within the handler. |

Only one loaded handler can own a given agent type. Any number of handlers can declare
`agent_type = None`.

Declare `capabilities` as a set of capability classes and `CapabilityReference` objects.
At class definition time the framework indexes the handler's own classes by `name` in a
dict and stores the references separately in the `capability_references` frozenset. When
the handler loads, the framework adds the referenced classes to the instance's
`capabilities` dict.

Capabilities run with the handler's `self.services`, plus an `agent_file_manager`
for the agent being tasked. Data they
[persist](../../persisting-extension-data.md) belongs to the handler, whichever agent
profile built the agent.

## Reusing capabilities from another handler

A handler can reuse the capabilities of another installed handler instead of copying them.
Put a `CapabilityReference` to the other handler's label in `capabilities`, and add the
label to `extension_dependencies`:

```python
from consortium.framework.agents import BaseAgentHandler, CapabilityReference

from .agent_capabilities import ScreenshotCapability


class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.recon_agent_plus"
    ...
    extension_dependencies = {"consortium.handlers.recon_agent>=0.1.0"}

    agent_type = "recon_agent_plus"
    capabilities = {
        ScreenshotCapability,
        CapabilityReference(
            "consortium.handlers.recon_agent", include={"ping", "shell"}
        ),
    }
```

`include` and `exclude` each take one non-empty capability name or a set of such names.
Only one of the two can be given. `include` must name at least one capability.

| Reference                                      | Capabilities reused       |
|------------------------------------------------|---------------------------|
| `CapabilityReference(label)`                   | All of them               |
| `CapabilityReference(label, include={"ping"})` | Only the ones named       |
| `CapabilityReference(label, exclude={"ping"})` | All except the ones named |

A handler can reference several handlers, and a referenced handler can have references of
its own: what it reuses can be reused from it in turn.

To replace a capability, exclude it and declare your own with the same name:

```python
capabilities = {
    CustomShellCapability,  # name = "shell"
    CapabilityReference("consortium.handlers.recon_agent", exclude="shell"),
}
```

The handler is refused and not loaded if:

- the referenced handler is missing, disabled or of an incompatible version, as for any
  [extension dependency](../../framework-api-overview.md#extension-dependencies-on-other-extensions)
- the label is not in `extension_dependencies`, or is not that of an agent handler
- `include` or `exclude` names a capability the referenced handler does not have
- two different capability classes end up with the same name

The same class reached through multiple handlers counts as one capability.

!!! warning "Prefer `include` for a handler you do not maintain"

    Without `include`, a capability added to the referenced handler is added to yours as
    well. If you already have one with that name, your handler stops loading until you
    exclude it. Name the capabilities you need, or pin the version in
    `extension_dependencies`.

References are resolved when the handler is loaded, after its `__init__`, which only sees
the handler's own capabilities. The referenced handler cannot be unloaded or reloaded while
yours is loaded.

A reused capability runs as if the handler had declared it: with that handler's
`self.services`, so the data it persists belongs to the handler that reuses it. Only the
server side is reused, so the agent has to implement the command and its messages as the
capability expects them.

### Sharing capabilities without an agent type

A handler that exists only for others to reuse sets `agent_type = None`. It owns no agent
type, so no agent can register with it:

```python
class AgentHandler(BaseAgentHandler):
    label = "consortium.handlers.common_file_capabilities"
    ...
    agent_type = None
    capabilities = {UploadCapability, DownloadCapability}
```

`agent_type` has to be written out: a handler that leaves it out is refused.

## How agents are matched to a handler

A `RegistrationMessageModel` identifies the agent in exactly one of two ways.

- With the `payload_id` of the payload it was generated from. The framework uses the agent
  type recorded on the payload.
- With an `agent_type` name supplied directly.

Registration is refused if no loaded handler owns the agent type.

An agent profile uses a handler by naming its agent type and depending on it. Continue to
[AgentTemplate](agent-template.md#the-agent-type) to link the two.
