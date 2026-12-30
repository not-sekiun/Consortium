# Framework API Overview

The framework is the extensible core of Consortium. Everything an operator interacts
with at runtime (listeners, agents, background plugins, and event hooks) is built from
**extensions**: self-contained projects that live under `consortium/extensions/` and are
discovered and loaded when the server starts.

This page covers the concepts that are shared across every extension type: how an
extension project is laid out, how extensions are identified (the difference between
labels, names, and IDs), and how dependencies are declared and resolved. For more
information on each type of extension, check the following pages:

- [Listeners Overview](listeners/listeners-overview.md)
- [Agents Overview](agents/agents-overview.md)
- [AgentHandler](agents/building-an-agent-profile/agent-handler.md)
- [Plugins Overview](plugins/plugins-overview.md)
- [Event Hooks Overview](event-hooks/event-hooks-overview.md)

The [runnable lifecycle](runnable-lifecycle.md) describes the states and hooks
shared by plugins, listeners and agent generators.

!!! tip "Scaffold an extension instead of writing it by hand"

    `consortium extension create` (see
    [Managing Extensions](../cli-usage/managing-extensions.md#creating-an-extension))
    generates a ready-to-edit project for any of the five extension types, with the
    directory, `manifest.json`, and commented reference stubs already in place. The
    concepts below still apply, and understanding them makes the generated files much
    easier to work with.

## The five extension types

| Type       | Directory                   | Entry point                          | What it does                                                    |
|------------|-----------------------------|--------------------------------------|-----------------------------------------------------------------|
| Listener   | `extensions/listeners/`     | `listener_template:ListenerTemplate` | Runs a network server that agents connect through               |
| Agent      | `extensions/agents/`        | `agent_template:AgentTemplate`       | Builds agent payloads                                           |
| Agent handler | `extensions/handlers/`   | `agent_handler:AgentHandler`         | Provides capabilities for one agent type or shares them with other handlers |
| Plugin     | `extensions/plugins/`       | `plugin:Plugin`                      | Runs a persistent background loop alongside the server          |
| Event hook | `extensions/event_hooks/`   | `event_hook:EventHook`               | Reacts to discrete framework events as they fire                |

Listeners and agents are **profiles**: several cooperating classes spread across a few
files. Agent handlers, plugins and event hooks have a single entry class. Regardless of type,
every extension follows the same discovery and identity rules described below.

## Extension project structure

Each extension is a directory under `consortium/extensions/`, by convention in its type's
folder. Extensions installed as a [bundle](../cli-usage/managing-extensions.md#extension-bundles)
stay together under `consortium/extensions/bundles/<name>/` by default. Every extension
directory contains a `manifest.json`, plus the module file(s) that hold the entry point class.

```
consortium/extensions/plugins/my_plugin/
├── manifest.json
└── plugin.py
```

`manifest.json` is what the loader looks for when it walks the extensions tree. It points
at the entry point class, declares whether the extension should be loaded, and says what
type of extension it is:

```json
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

- `entry_point` is `<module>:<Class>`, where `<module>` is the module file (without the
  `.py`) relative to the extension directory. Each type has a conventional entry point
  class name, listed in the table above.
- `enabled` controls whether the loader picks the extension up. Set it to `false` to
  leave an extension in place but unloaded. The server configuration can also
  [disable whole types of extension](../server-usage/server-configuration.md#disabling-extensions).
- `type` is required: `plugin`, `event-hook`, `listener`, `agent` or `agent-handler`. It, not the folder,
  decides what kind of extension the loader treats it as. A manifest without a `type`, or
  with an unknown one, is not loaded.

The loader recursively searches the whole extensions directory for `manifest.json` files,
so an extension folder can sit at any depth (for example
`extensions/agents/consortium/eula/python/`), and outside its type's folder too, although keeping
it there is the convention. An extension directory nested inside another extension is not
loaded.

## Identity: labels, names, and IDs

Every extension carries three distinct kinds of identifier, and they are easy to confuse.
They exist for different reasons and are set at different times.

| Identifier | Example                           | Set by            | Stable?                       | Purpose                                                         |
|------------|-----------------------------------|-------------------|-------------------------------|-----------------------------------------------------------------|
| **Label**  | `consortium.plugins.agent_report` | Extension author  | Yes (fixed for the extension) | Globally unique reference used for persistence and dependencies |
| **Name**   | `Agent Report Plugin`             | Author / operator | No (freely editable)          | Human-readable display text                                     |
| **ID**     | `f47ac10b-...` (`uuid.UUID`)      | Framework         | No (new one every run)        | Identifies one running instance for the duration of the server  |

### Label

The `label` is the extension's stable, globally unique identifier. It is a class
attribute the author declares, and it is validated at class-definition time (a missing,
empty or invalid label fails at import, not at runtime). A label may contain only ASCII
letters, digits, `.`, `_` and `-`, and must start and end with a letter or digit. Because it never changes, the framework
uses it wherever an extension must be referenced durably:

- In persisted configuration and across server restarts.
- As the key that other extensions target when they declare a dependency (see
  [Extension dependencies](#extension-dependencies-on-other-extensions)).

Because labels must be unique and stable across an entire installation, they follow a
**reverse-DNS naming convention**:

```
<namespace> . <extension-type> . <extension-name>
```

```text
consortium.plugins.agent_report
consortium.listeners.tcp_json
consortium.event_hooks.agent_activity_tracker
acme.agents.recon_agent
```

- `<namespace>` is a vendor or author namespace (the built-in extensions use
  `consortium`). Pick your own for extensions you publish, so your labels never collide
  with anyone else's.
- `<extension-type>` is one of `listeners`, `agents`, `handlers`, `plugins`, or
  `event_hooks`.
- `<extension-name>` is a `snake_case` name for the specific extension.

The label is deliberately **not** derived from the directory path or the file name, so
you can move or rename an extension's folder without breaking references to it. The label
is the contract; the folder layout is just where the code happens to live.

### Name

The `name` is the human-readable display text shown in the client and logs. It is
free-form and can be changed at any time without consequence, because nothing references
an extension by its name.

- For plugins, event hooks and agent handlers, `name` is a class attribute the author sets.
- Listener and agent profiles also have a class-level `name`, but that is the name of
  the profile. Each running listener or agent has its own separate instance name,
  supplied when it is created or registered and editable by the operator. A single
  agent profile can therefore produce many differently named running agents.

If an extension omits `name`, the framework falls back to using the `label` as the display
name.

### ID

An **ID** identifies a single running instance, not the extension definition. Each
plugin, listener, agent, agent handler, or event hook is assigned a `uuid.UUID`
(`self.plugin_id`, `self.listener_id`, `self.agent_id`, `self.agent_handler_id`,
`self.event_hook_id`) when it is instantiated. IDs
are generated fresh every time and are **not** stable across restarts, so they are only
useful for addressing a live instance during the current server session, never for
durable references.

### Label vs. name vs. ID at a glance

- Use the **label** when you need to refer to an extension definition durably (config,
  dependencies). One label, fixed forever.
- Use the **name** for anything a human reads. Cosmetic, editable, non-unique.
- Use the **ID** to address one live instance right now. Ephemeral, framework-assigned.

!!! note "Type names are a different thing"

    A `listener_type` or `agent_type` (for example `tcp_json` or `recon_agent`) is not an
    extension label. A listener type names a transport, and matches agents to the listeners
    they may connect through (an agent template lists
    `compatible_listener_types = {"tcp_json"}`). An agent type names a family of agents,
    and matches them to the agent handler that owns it. Several profiles can share a type
    name; a label identifies a single extension project. See
    [The listener type](listeners/building-a-listener-profile/listener-template.md#the-listener-type)
    and [AgentHandler](agents/building-an-agent-profile/agent-handler.md).

## Shared metadata

Alongside `label` and `name`, every extension entry class declares the same core
metadata. It is all validated at class-definition time, so malformed values fail at
import rather than surfacing later at runtime.

| Attribute                      | Type       | Default    | Description                                                          |
|--------------------------------|------------|------------|----------------------------------------------------------------------|
| `label`                        | `str`      | (required) | Stable reverse-DNS identifier (see above)                            |
| `name`                         | `str`      | `label`    | Human-readable display name                                          |
| `description`                  | `str`      | `""`       | Short description of what the extension does                         |
| `version`                      | `str`      | `None`     | The extension's own version, a PEP 440 version                       |
| `compatible_framework_version` | `str`      | `None`     | PEP 440 specifier for the framework versions this extension supports |
| `authors`                      | `set[str]` | `set()`    | Author names                                                         |

`version` is the extension's own version string (for example `"0.1.0"`), parsed as a
[PEP 440 version](https://peps.python.org/pep-0440/). It is what other extensions match
against when they depend on this one.

`compatible_framework_version` is a
[PEP 440 version specifier](https://peps.python.org/pep-0440/) (for example `">=0.1.0a1"`).
At load time the framework compares the running framework version against this specifier
and refuses to load an extension that does not cover it. Note that under PEP 440,
prerelease versions such as `0.1.0a1` do not satisfy `">=0.1.0"`, so include the
prerelease lower bound (for example `">=0.1.0a1"`) while targeting prerelease builds.
Leave it unset for no constraint, or pin it when the extension relies on a specific
framework API.

## Dependency management

An extension can depend on two very different things, and the framework treats them
separately:

1. **Third-party Python packages** from PyPI (declared in `pyproject.toml`).
2. **Other Consortium extensions** (declared as `extension_dependencies` on the class).

### Third-party dependencies (PyPI packages)

If an extension imports a package that is not part of the standard library or the
framework, declare it in a `pyproject.toml` in the extension project's root directory,
next to `manifest.json`:

```toml
[project]
name = "consortium.my-plugin"
version = "0.1.0"
dependencies = [
    "aiohttp",
    "some-package>=1.0",
]
```

Every extension `pyproject.toml` that participates in the workspace must declare a
`[project]` table with a non-empty `name` and a literal, non-empty `version` (as
required by `uv` and enforced by the startup dependency syncer).

Third-party extension dependencies are handled in two distinct layers:

1. **Server startup.** Consortium validates extension project metadata, updates
   `tool.uv.workspace.members` in the root `pyproject.toml` and locks the workspace.
   It checks the installed environment even when `uv.lock` is unchanged. If packages
   need updating, it runs an inexact sync, verifies the result and restarts the server.
   Extensions disabled in their manifests are excluded from the workspace. Extensions
   of a [disabled type](../server-usage/server-configuration.md#disabling-extensions)
   stay in the workspace but are skipped during installation. Previously installed
   packages remain in place.
2. **Extension loading.** The loader checks each entry in `[project].dependencies`
   against installed package metadata without importing the dependency. If a package
   is missing or its version fails the requirement, the loader skips the extension
   and logs the reason.

When developing an extension manually inside the `uv` workspace, you can also manage its
dependencies ahead of a server restart:

1. From the extension project's root directory, run `uv add <package>`.
2. Let `uv` update that extension's `pyproject.toml` and the workspace lockfile.
3. Run `uv sync --all-packages` so the server environment contains the dependency.

### Extension dependencies (on other extensions)

An extension can also require that another Consortium extension is present and loaded
first. These are declared as `extension_dependencies`, a set of
[PEP 508 requirement](https://peps.python.org/pep-0508/) strings whose names are the
**labels** of the extensions you depend on:

```python
class Plugin(BasePlugin):
    label = "consortium.plugins.agent_report"
    ...
    extension_dependencies = {
        "consortium.plugins.persistence_plugin>=0.1.0",
    }
```

Each entry is a label, optionally followed by a version specifier. The label must match
exactly, case and separators included: unlike Python package names, labels are not
normalized, so `Consortium.Plugins.Persistence_Plugin` does not match
`consortium.plugins.persistence_plugin`. Extras (`label[extra]`), environment markers
(`; python_version >= "3.12"`) and URLs (`label @ https://...`) are refused when the class
is defined.

Because a label is stable and unique, it is a safe thing to depend on. At load time the
framework:

1. Skips every extension whose label is also used by another extension in the same load,
   or by one that is already loaded.
2. Confirms every named dependency label is registered, and that its `version` satisfies
   the specifier (missing or incompatible dependencies cause the dependent extension to
   be skipped, not the whole load to fail).
3. Builds a dependency graph from the surviving extensions and topologically sorts it, so
   an extension is always started after everything it depends on.
4. Skips the extensions in a dependency cycle and logs the cycle. The rest still load.

An extension that depends on a skipped extension is skipped too, and so on down the
graph. Each skipped extension is logged with the reason.

An extension can depend on an extension of any type: an event hook on a plugin, a plugin
on an agent profile, a listener profile on an event hook, and so on. Extensions that do
not depend on each other load in the order listener profiles, agent handlers, agent
profiles, event hooks, plugins.

## How the server loads and shuts down extensions

At startup the server discovers every extension once and puts them all in one dependency
order, then loads them in two stages:

1. **Register.** Each extension is created (its `__init__()` runs), set up (`on_setup()`
   for plugins and event hooks) and registered, in dependency order. A dependency counts as satisfied as soon as it is
   registered, so when your `on_setup()` runs, everything you depend on has been set up,
   but a plugin you depend on may not be running yet.
2. **Start.** Each plugin with `autostart` set is started, in the same order, so a plugin
   is always started after the plugins it depends on. A plugin that fails to start stays
   registered, and so do the extensions that depend on it.

By default, `on_setup()` has 60 seconds to finish. After that it is cancelled, and the
extension fails to load. A plugin has 30 seconds to start. After that its start is
cancelled, and it stays registered without running. An operator can change these and the
limits below, see [Extension time limits](../server-usage/server-configuration.md#extension-time-limits).

An extension that cannot be discovered, resolved or registered is logged and skipped,
together with what depends on it; the others still load. The `__init__()` of an extension
skipped for a dependency or label conflict never runs. Any HTTP routes an extension
registered before it failed to load are removed.

At shutdown the server first emits `SERVER_STOPPING` and stops the running listeners and
agent generators. One that does not stop within 10 seconds, or refuses to, is cancelled.
Then it shuts the extensions down:

1. Every running plugin is stopped, last loaded first, so a plugin never sees one it
   depends on stop before it. A plugin that does not stop within 10 seconds, or refuses
   to, is cancelled.
2. Every extension is torn down (`on_teardown()` for plugins and event hooks), one at a time and never before an
   extension that depends on it, whatever their types. Otherwise plugins go first, then
   event hooks, agent profiles, agent handlers and listener profiles, last loaded first. So
   an event hook still receives the events plugins emit while they tear down.
   `on_teardown()` has 10 seconds to finish. After that it is cancelled and the shutdown
   goes on. See
   [Event Hook Teardown](event-hooks/building-an-event-hook/event-hook-teardown.md) for
   what happens to a hook's running handlers.

Extensions are not swapped while the server runs: to pick up a changed, added or removed
extension, restart the server. Starting it with `--reload` (see
[Server Usage](../server-usage/server-usage-overview.md)) restarts it for you whenever a
file under `consortium/extensions/` changes.

## Where to go next

- See how extensions fit into the rest of the system:
  [Core Concepts](../getting-started/core-concepts.md).
- Find the right service for a task: [Working with Services](working-with-services.md), or
  follow a goal-based walkthrough in [Tutorials](tutorials/tutorials-overview.md).
- Build one end to end: [Listeners](listeners/listeners-overview.md),
  [Agents](agents/agents-overview.md),
  [Agent handlers](agents/building-an-agent-profile/agent-handler.md), [Plugins](plugins/plugins-overview.md),
  [Event Hooks](event-hooks/event-hooks-overview.md).
- Store data that survives restarts:
  [Persisting Extension Data](persisting-extension-data.md).
- Skip the boilerplate with `consortium extension create` (see
  [Managing Extensions](../cli-usage/managing-extensions.md#creating-an-extension)).
