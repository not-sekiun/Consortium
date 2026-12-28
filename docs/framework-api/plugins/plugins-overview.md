# Plugins Overview

A plugin is a server extension that can run once or stay active in the background.
Plugins can poll external services, schedule periodic work or run integrations
independently of any specific agent, listener or user action.

## Plugins vs event hooks

|                 | Plugin                                               | Event Hook                            |
|-----------------|------------------------------------------------------|---------------------------------------|
| Execution model | One-shot or long-running async task                  | Called on each matching event         |
| Lifecycle       | Setup, zero or more runs, teardown                   | Setup, triggered (N times), teardown  |
| Use case        | Periodic work, long-running integrations             | Reacting to discrete framework events |

Use a plugin when your task runs independently. Use an event hook when your
logic is a direct response to something the framework emitted.

## How plugins run

At startup the server [registers extensions in dependency order](../framework-api-overview.md#how-the-server-loads-and-shuts-down-extensions),
calling each plugin's `on_setup()` once. After registration it starts the plugins with
`autostart = True` in the same order.

A plugin can run several times between `on_setup()` and `on_teardown()`.
The [runnable lifecycle](../runnable-lifecycle.md) describes the hooks for each run.
At shutdown the server stops any plugins still running, then calls `on_teardown()`
on every registered plugin.

## autostart

`autostart` defaults to `True`. With `autostart = False`, the plugin stays registered
in `INITIALIZED` until started through
[`PluginsService`](../../reference/services/plugins-service-reference.md). Other plugins
can access it through `self.services.plugins`. Consortium does not currently
expose a REST API endpoint for plugin lifecycle management.

A plugin can subscribe to events in `on_setup()` and wait on `stop_event` in
`on_running()`. Its handlers can check the plugin's state before acting on events.

```python
class Plugin(BasePlugin):
    ...
    autostart = True  # started with the server (default)
    autostart = False  # loaded only; start via PluginsService
```

## Project structure

By default, a standalone plugin lives under `consortium/extensions/plugins/`. The
directory must contain at minimum two files:

```
consortium/extensions/plugins/my_plugin/
├── manifest.json
└── plugin.py
```

`manifest.json` tells the framework where to find the plugin class and whether to load
it:

```json
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

If your plugin has third-party Python dependencies, declare them in a `pyproject.toml`
alongside the manifest (a literal, non-empty `version` field is required by `uv` and
enforced by the server's startup dependency syncer):

```toml
[project]
name = "consortium.my-plugin"
version = "0.1.0"
dependencies = [
    "aiohttp",
    "some-package>=1.0",
]
```

## Lifecycle states

See the [shared state diagram](../runnable-lifecycle.md#state-transitions) for the
states reported by `self.status.state`. The plugin guides cover
[startup](building-a-plugin/plugin-startup.md),
[shutdown](building-a-plugin/plugin-shutdown.md) and
[error handling](building-a-plugin/plugin-error-handling.md).

## Real-world examples

- `consortium/extensions/plugins/persistence/` restores listeners and agent generators
  on server restart, and starts the listeners that were running. It subscribes to
  `SERVER_STARTED` (read the extension store and recreate them) and `SERVER_STOPPING` (save
  the current ones, before the server stops them) in `on_setup`. Its `on_running` only waits on `stop_event`, so it
  shows as running, and its handlers do nothing while it is stopped.

- `consortium/extensions/plugins/debug_console/` launches an interactive REPL in
  `on_started` and runs its prompt loop inside `on_running`, giving operators direct
  Python access to the [services available to plugins](../../reference/services/services-overview.md).

- `consortium/extensions/plugins/auto_updater/` performs a one-shot check in
  `on_running`
  and exits naturally (triggering `on_completed`), demonstrating plugins that do not
  need a persistent loop.
