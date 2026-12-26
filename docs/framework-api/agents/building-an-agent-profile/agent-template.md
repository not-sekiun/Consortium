# AgentTemplate

`AgentTemplate` is the configuration schema and factory for `AgentGenerator` instances.
Its structure mirrors `ListenerTemplate`: it declares options, validates parameters, and
links the profile's generator to the [agent handler](agent-handler.md) that runs the
generated agents' tasks. It also declares which listener types the generated agent can
connect through.

## Required class attributes

```python
from consortium.framework.agents import BaseAgentTemplate
from consortium.framework.options import ChoiceValueOption, SingleValueOption

from .agent_generator import AgentGenerator


class AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.recon_agent"
    name = "Recon Agent"
    description = "..."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_generator = AgentGenerator  # class that builds the payload -- not an instance
    agent_type = "recon_agent"  # owned by the agent handler below
    extension_dependencies = {"consortium.handlers.recon_agent"}
    compatible_listener_types = {"tcp_json"}
```

`agent_generator` must be the class itself, not an instance.
`create_agent_generator()` binds each generator to its `creating_agent_template`.
The generator's `agent_type` and `compatible_listener_types` properties read from
that template. Read these values from the created instance, since multiple templates
can share the same generator class.

## The agent type

`agent_type` must be a non-empty string naming the type of the generated agents. The
[agent handler](agent-handler.md) that owns it decides what those agents can be tasked
with. The handler is a separate extension, so list its label in `extension_dependencies`:

```python
extension_dependencies = {"consortium.handlers.recon_agent"}
agent_type = "recon_agent"
```

If none of the `extension_dependencies` is an agent handler that owns the agent type, the
profile is refused and not loaded. Any number of agent profiles can use the same handler.
The handler cannot be unloaded while a loaded profile depends on it.

To give an agent capabilities of its own, write a handler for it with its own agent type.

## compatible_listener_types

`compatible_listener_types` is a set of listener type names: the `listener_type` strings
of listener templates. It declares which listeners the generated agent can connect through.
Listeners and listener templates returned by the server list the agent templates that name
their listener type, under `compatible_agent_templates`.

Creating an agent generator via `create_agent_generator()` or the agent-templates REST
API takes only the template ID, options, and optional name/description; it does not bind
to a listener or validate `compatible_listener_types`.

```python
compatible_listener_types = {"tcp_json"}
```

If an agent supports multiple transports (e.g. HTTP and raw TCP) and you have separate
implementations, list all the listener types the agent can connect through.

## Options

Options follow exactly the same pattern as `ListenerTemplate` (including that options
with `required=True` must always be passed in `parameters`, even when they declare a
`default_value`; only `required=False` options fall back to `default_value` when
omitted). They declare the parameters an operator supplies when creating an agent
generator:

```python
options = {
    SingleValueOption(
        name="remote_host",
        description="Listener host address the agent connects back to.",
        required=False,
        default_value="127.0.0.1",
        value_type=str,
    ),
    SingleValueOption(
        name="remote_port",
        description="Listener port the agent connects back through.",
        required=False,
        default_value=4444,
        value_type=int,
        greater_than_or_equal_to=1,
        less_than_or_equal_to=65535,
    ),
    ChoiceValueOption(
        name="format",
        description="Output format: 'script' for a .py file, 'oneliner' for a one-line command.",
        required=False,
        default_value="script",
        available_values={"script", "oneliner"},
    ),
}
```

Cross-field validation uses the same `validating_function` pattern as
`ListenerTemplate`.

Options configure the generator. They do **not** supply its display name or
description: those are separate metadata arguments to `create_agent_generator()`,
described below. A template may still declare an option called `name` or `description`
if that is genuinely a parameter of the generator it builds, and the framework will
treat it as an ordinary option with no special meaning.

## Naming a generator

A generator's name and description are display metadata and are **never** derived from
its parameters. `create_agent_generator()` takes them as arguments in their own right,
separately from `parameters`:

```python
generator = agent_template.create_agent_generator(
    name="Recon dropper build",  # omit or pass None for a generated name
    description="for the file server",
    parameters={"remote_host": "10.0.0.5", "remote_port": 8443},
)
```

When `name` is `None` the generator generates a random human-readable name for itself.
There is no template hook for supplying a default: a name is either explicit or
generated. Consequently, updating a generator's parameters later never changes its
name, and two generators built from identical parameters are still told apart by their
names.

## Complete template

```python
from consortium.framework.agents import BaseAgentTemplate
from consortium.framework.options import ChoiceValueOption, SingleValueOption

from .agent_generator import AgentGenerator


class AgentTemplate(BaseAgentTemplate):
    label = "consortium.agents.recon_agent"
    name = "Recon Agent"
    description = (
        "A lightweight Python reconnaissance agent that supports shell execution "
        "and file download over a raw TCP JSON protocol."
    )
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    agent_generator = AgentGenerator
    agent_type = "recon_agent"
    extension_dependencies = {"consortium.handlers.recon_agent"}
    compatible_listener_types = {"tcp_json"}

    options = {
        SingleValueOption(
            name="remote_host",
            description="Listener host address the agent connects back to.",
            required=False,
            default_value="127.0.0.1",
            value_type=str,
        ),
        SingleValueOption(
            name="remote_port",
            description="Listener port the agent connects back through.",
            required=False,
            default_value=4444,
            value_type=int,
            greater_than_or_equal_to=1,
            less_than_or_equal_to=65535,
        ),
        ChoiceValueOption(
            name="format",
            description="Output format: 'script' for a .py file, 'oneliner' for a one-line command.",
            required=False,
            default_value="script",
            available_values={"script", "oneliner"},
        ),
    }
```
