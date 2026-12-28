# Persistence Plugin

Saves listeners and agent generators during a clean server shutdown and recreates them on
the next startup. Listeners that were running at shutdown are started again automatically.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.plugins.persistence_plugin` |
| Extension path     | `plugins/persistence` |
| Enabled by default | Yes |
| Autostart          | Yes |

## Behavior

The plugin subscribes to `SERVER_STOPPING` and `SERVER_STARTED` in `on_setup()` and unsubscribes
in `on_teardown()`. It handles those events only while it is running.

### Saving state on shutdown

On `SERVER_STOPPING` (emitted before the server stops active listeners and generators), the
plugin saves all existing listeners (including whether each was running) and all agent
generators in its extension store, which is part of the server's database.

The `saved` collection has one entry for `listeners` and one for `agent_generators`. Each maps
template labels to what was created from them:

```json
{
    "consortium.listeners.http_consortium": [
        {
            "previously_running": true,
            "name": "primary-http",
            "description": "Main HTTP listener",
            "parameters": {"port": 8080}
        }
    ]
}
```

### Restoring state on startup

On `SERVER_STARTED`, the plugin recreates each saved listener and agent generator from its
matching template using the saved `name`, `description`, and `parameters`:

1. **Listeners** are restored first. The ones that were running are started again, unless
   the [configuration](#configuration) says otherwise. A listener that fails to start remains
   created so an operator can start it manually.
2. **Agent generators** are created only (never automatically started).

### Safety and error handling

Restore failures never block server startup:

- A listener or agent generator whose template is missing, or that fails to be created, is
  logged and skipped. The next save drops it. To keep it, stop the plugin before the server
  shuts down.
- Listeners and agent generators are saved separately. What was saved of a kind is replaced
  only if that kind was restored during the current server run. If the database cannot be
  read, templates of that kind cannot be queried, or startup fails before the restore
  completes, what was saved is kept.
- Each kind is saved in a single step, so a crash cannot leave only part of it saved.

## Configuration

`config.json` in the extension directory chooses what is saved and restored, and which
listeners start again:

```json
{
    "listeners": {
        "persist": true,
        "autostart": true,
        "labels": {}
    },
    "agent_generators": {
        "persist": true,
        "labels": {}
    }
}
```

| Field       | Applies to                     | Default | Description                                                                                                        |
|-------------|--------------------------------|---------|--------------------------------------------------------------------------------------------------------------------|
| `persist`   | Listeners and agent generators | `true`  | Whether they are saved and restored.                                                                               |
| `autostart` | Listeners                      | `true`  | Whether listeners that were running at shutdown are started again. With `false`, they are created but not started. |
| `labels`    | Listeners and agent generators | `{}`    | Settings for the listeners or agent generators of one profile, by the label of its template.                       |

A setting under `labels` wins over the one above it, and a setting that is left out there
keeps the one above it. For example, this restores HTTP listeners without starting them, and
only persists the agent generators of the Go Eula agent:

```json
{
    "listeners": {
        "labels": {
            "consortium.listeners.http_consortium": {"autostart": false}
        }
    },
    "agent_generators": {
        "persist": false,
        "labels": {
            "consortium.agents.eula_golang": {"persist": true}
        }
    }
}
```

`autostart` never starts a listener that was stopped at shutdown. What `persist` excludes is
not restored at the next startup either, and is gone from the store after the next shutdown.

The configuration is read when the plugin loads. Restart the server after editing it. A
`config.json` that is missing, malformed, or has unknown keys stops the plugin from loading,
and what was saved is kept.

## Enabling and usage

The plugin is enabled by default and autostarts with the server. Stopping the plugin before
shutdown skips saving so what was saved before is kept.

To disable persistence across restarts:

```shell
uv run consortium.py extension disable plugins/persistence
```

To clear saved state, stop the server and run:

```shell
uv run consortium.py extension clear-data consortium.plugins.persistence_plugin
```

## Notes

- The server needs a persistent database, as in the default configuration. With an in-memory
  database, saved state is lost when the server exits.
- State is captured only on clean shutdown. If the process is killed abruptly, what the
  previous clean shutdown saved is kept.
- Restoration occurs only during `SERVER_STARTED`. Loading or reloading the plugin while the
  server is already running neither restores nor overwrites saved state until the next
  restart.
- Saved listeners and agent generators are matched by template `label`. Relabeling a template
  orphans what was saved from it, and the next save drops it.
- Listener and generator parameters are saved verbatim in plaintext. Any sensitive values
  configured as parameters are written to the database.
