# ListenerTemplate

`ListenerTemplate` is the configuration schema and factory for `Listener` instances. It
names the transport the listener speaks, declares what parameters an operator must supply
when creating a listener, validates them, and derives the listener's network endpoint.

## Required class attributes

```python
from consortium.framework.listeners import BaseListenerTemplate

from .listener import Listener


class ListenerTemplate(BaseListenerTemplate):
    label = "consortium.listeners.tcp_json"  # unique dotted identifier
    name = "TCP JSON Listener"  # human-readable display name
    description = "..."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}

    listener = Listener  # class to instantiate -- not an instance
    listener_type = "tcp_json"  # name of the transport
```

`listener` and `listener_type` are the two framework-required class attributes.
`listener` must be the class itself, not an instance. `create_listener()` binds
`creating_listener_template` and `services` on each new listener before its
constructor runs, so a constructor override can already use them. Calls that need the
listener's identity, such as `self.services.connected_agents_service` and
`self.connected_agents`, need `listener_id`, so make them after `super().__init__()`.
The listener's
`listener_type` property reads the type from that creating template, so templates can
share a listener class while each instance retains its own binding.

## The listener type

`listener_type` names the transport protocol, so the framework can match this listener
with the agents that can connect through it. It must be a non-empty string. Listener
templates that speak the same protocol should use the same name.

Agent templates list the names they support in `compatible_listener_types`:

```python
# In an agent template -- links back to the listener type by name
class AgentTemplate(BaseAgentTemplate):
    compatible_listener_types = {"tcp_json"}
```

Each listener and listener template the server sends to clients lists, under
`compatible_agent_templates`, the loaded agent templates that name its listener type.

## Options

Options declare the parameters an operator must supply when creating a listener
instance.
They are validated when `create_listener()` is called. Declare them as a set assigned
to the `options` class attribute:

```python
from consortium.framework.options import SingleValueOption

options = {
    SingleValueOption(
        name="local_host",
        description="IP address to bind the TCP server to.",
        required=True,
        default_value="0.0.0.0",
        value_type=str,
    ),
    SingleValueOption(
        name="local_port",
        description="TCP port to listen on.",
        required=True,
        default_value=4444,
        value_type=int,
        greater_than_or_equal_to=1,
        less_than_or_equal_to=65535,
    ),
}
```

The framework converts the set into a name-keyed dict at class definition time.
Required-option presence is checked **before** defaults are filled in: any option with
`required=True` must always be supplied in `parameters`, even if it also declares a
`default_value` (which serves as a suggested/pre-filled value for callers). Only options
with `required=False` are automatically populated with their `default_value` (or `None`
when no default is declared) when omitted.

Options configure the listener. They do **not** supply its display name or description:
those are separate metadata arguments to `create_listener()`, described in
[Naming a listener](#naming-a-listener) below. A template may still declare an option
called `name` or `description` if that is genuinely a parameter of the listener it
builds, and the framework will treat it as an ordinary option with no special meaning.

### Available option types

| Option class                   | Value type                    | Key constraints                                                                                            |
|--------------------------------|-------------------------------|------------------------------------------------------------------------------------------------------------|
| `SingleValueOption`            | `str`, `int`, `float`, `bool` | `greater_than`, `less_than`, `minimum_length`, `maximum_length`, `validating_regex`, `validating_function` |
| `ListValueOption`              | List of primitive             | `allow_duplicates`, `validating_regex`, `validating_function` per element                                  |
| `ChoiceValueOption`            | One primitive (`str`, `int`, `float`, `bool`) | `available_values`                                                                              |
| `DictionaryValueOption`        | `dict[str, primitive]`        | `value_type` for all values                                                                                |
| `ToggleableChoicesValueOption` | `dict[str, bool]`             | Keys must be declared in `available_values`; values toggle each choice                                     |

For example, a toggleable choice value is `{"feature_a": true, "feature_b": false}`
in JSON, rather than a list of selected names.

## Cross-field validation

When validation requires inspecting multiple options together, provide a
`validating_function`. It receives the complete resolved parameters dict after all
individual option validations have passed:

```python
from consortium.framework.signal_exceptions import OptionValueValidationError


def _validate_loopback_warning(parameters: dict) -> None:
    if parameters["local_host"] != "127.0.0.1" and parameters["local_port"] < 1024:
        raise OptionValueValidationError(
            "Ports below 1024 require root on non-loopback interfaces. "
            "Use a port >= 1024 or bind to 127.0.0.1.",
        )


class ListenerTemplate(BaseListenerTemplate):
    ...
    validating_function = _validate_loopback_warning
```

The function takes the full parameters dict and must raise `OptionValueValidationError`
on failure. The framework converts it to a `@staticmethod` automatically.

## Resolving the endpoint

`resolve_listener_endpoint` is an abstract method that every template must implement:

```python
def resolve_listener_endpoint(self, parameters: dict) -> str:
    return f"tcp://{parameters['local_host']}:{parameters['local_port']}"
```

It is always called when a listener is created, and the returned string becomes
`self.endpoint` on the listener instance. An endpoint uniquely identifies the address
the listener can be reached at, so deriving it from the parameters is the whole point.

## Naming a listener

A listener's name and description are display metadata and are **never** derived from
its parameters. `create_listener()` takes them as arguments in their own right,
separately from `parameters`:

```python
listener = listener_template.create_listener(
    name="Edge TCP listener",  # omit or pass None for a generated name
    description="external perimeter",
    parameters={"local_host": "0.0.0.0", "local_port": 8443},
)
```

When `name` is `None` the listener generates a random human-readable name for itself.
There is no template hook for supplying a default: a name is either explicit or
generated. Consequently, updating a listener's parameters later never changes its name,
and two listeners built from identical parameters are still told apart by their names.

The fully assembled `ListenerTemplate` is shown in
[Complete Listener Profile](complete-listener-profile.md).

Continue to [The Agent-Listener Protocol](listener-protocol.md) to see what the
`Listener` class must accomplish.
