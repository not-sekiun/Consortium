# Project Setup

This guide builds a complete listener profile step by step. The profile we will write is
a **TCP JSON Listener**: a raw TCP server that exchanges newline-delimited JSON messages
with connected agents. By the time we reach
[Complete Listener Profile](complete-listener-profile.md), it will demonstrate every
major listener concept, from naming its transport to fulfilling the full agent-listener
protocol.

## The two classes

A listener is never a single class. Every listener profile is two cooperating classes,
written together and loaded as one unit. We will build them in order, one page at a time:

| Step | Class              | File                   | Role                                              |
|------|--------------------|------------------------|---------------------------------------------------|
| 1    | `ListenerTemplate` | `listener_template.py` | Configuration schema and factory for listeners    |
| 2    | `Listener`         | `listener.py`          | The running network server                        |

Between the two we pause on [The Agent-Listener Protocol](listener-protocol.md):
the contract the `Listener` class exists to satisfy.

!!! tip "Scaffold it instead"

    Rather than creating these files by hand, you can generate a ready-to-edit listener
    profile (directory, `manifest.json`, and commented `listener_template.py` and
    `listener.py` files) with
    `consortium extension create listener <name>` (see
    [Managing Extensions](../../../cli-usage/managing-extensions.md#creating-an-extension)).
    This guide is still worth reading to understand what the generated files do.

## Setting up the project files

By default, a standalone listener profile lives under `consortium/extensions/listeners/`.
Create a directory for the profile now.

```
consortium/extensions/listeners/tcp_json/
├── manifest.json
├── listener_template.py
└── listener.py
```

`manifest.json` points the extension loader at the profile entry class. The entry point
format is `<module>:<class>`, and by convention it must always be
`listener_template:ListenerTemplate`:

```json
{
    "entry_point": "listener_template:ListenerTemplate",
    "enabled": true,
    "type": "listener"
}
```

`enabled` controls whether the loader picks up the profile when the server starts. Set it
to `false` to leave the profile in place but unloaded.

Continue to [ListenerTemplate](listener-template.md) to name the transport and declare the
configuration schema.
