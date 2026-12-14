# ListenerType

`ListenerType` is the simplest class in a listener profile. Its only job is to name the
transport family, so the framework can match this listener with the agents allowed to
connect through it.

## Declaring a listener type

`listener_type.py` declares the transport family name:

```python
from consortium.framework.listeners import BaseListenerType


class ListenerType(BaseListenerType):
    name = "tcp_json"
```

`name` is the only required attribute. It must be a non-empty string, and should be
unique across all listener types in your installation so `C2TypesService` lookups by
name resolve unambiguously. At class-definition time, `BaseListenerType` validates that
`name` is present, is a `str`, and is non-empty (raising
`ListenerTypeConfigurationParameterTypeError` or `EmptyListenerTypeNameError` at
import); it does not check for duplicate names across profiles.

## Linking agents to this listener

Agent templates reference this name in their `compatible_listener_types` set to declare
which listeners they are allowed to connect through:

```python
# In an agent template -- links back to the listener type by name
class AgentTemplate(BaseAgentTemplate):
    compatible_listener_types = {"tcp_json"}
```

Each listener and listener template the server sends to clients lists, under
`listener_type.registered_compatible_agent_types`, the loaded agent types whose templates
name this listener type as compatible. The server works this list out from the agent
profiles loaded each time it sends one, so it follows agent profiles as they are loaded
and unloaded.

Continue to [ListenerTemplate](listener-template.md) to declare the configuration schema.
