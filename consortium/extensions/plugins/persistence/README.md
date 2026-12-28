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
in `on_teardown()`. It handles those events only while in the `RUNNING` state.

### Saving state on shutdown

On `SERVER_STOPPING` (emitted before the server stops active listeners and generators), the
plugin writes all existing listeners (including whether each was running) and all agent
generators to `persistence.json` in the plugin's root directory, grouped by template label:

```json
{
    "listeners": {
        "consortium.listener_templates.http_listener": [
            {
                "previously_running": true,
                "name": "primary-http",
                "description": "Main HTTP listener",
                "parameters": {"port": 8080}
            }
        ]
    },
    "agent_generators": {
        "consortium.agent_templates.http_agent": [
            {
                "name": "windows-http",
                "description": "HTTP agent generator for Windows targets",
                "parameters": {"callback_host": "10.0.0.1"}
            }
        ]
    }
}
```

### Restoring state on startup

On `SERVER_STARTED`, the plugin reads `persistence.json` and recreates each saved entry from
its matching template using the saved `name`, `description`, and `parameters`:

1. **Listeners** are restored first. Entries with `"previously_running": true` are created
   and started; entries with `"previously_running": false` are created only. If a listener
   is created but fails to start, it remains created so an operator can start it manually.
2. **Agent generators** are created only (never automatically started).

### Safety and error handling

Restore failures never block server startup:

- A missing or empty `persistence.json` (or missing section) is treated as nothing to
  restore.
- Individual entries referencing a missing template, missing required fields (including a
  non-boolean `previously_running`), or failing creation are logged and skipped.
- If templates of one kind cannot be queried, that section is skipped during restore and
  preserved verbatim on the next save.
- `persistence.json` is overwritten only after a restore pass finishes cleanly during the
  current server run. If the file is invalid JSON or has an unexpected top-level structure,
  or if startup fails before restore completes, the existing file is left untouched so it
  can be repaired manually.
- Writes use atomic replacement so a crash mid-write cannot leave a truncated file.

## Enabling and usage

The plugin is enabled by default and autostarts with the server. Stopping the plugin before
shutdown skips saving so the existing snapshot is preserved.

To disable persistence across restarts:

```shell
uv run consortium.py extension disable plugins/persistence
```

To clear saved state, stop the server and either delete `persistence.json` in
`consortium/extensions/plugins/persistence/` or replace its contents with `{}`.

## Notes

- Snapshots are captured only on clean shutdown. If the process is killed abruptly,
  `persistence.json` retains the previous clean shutdown snapshot.
- Restoration occurs only during `SERVER_STARTED`. Loading or reloading the plugin while the
  server is already running neither restores nor overwrites the snapshot until the next
  restart.
- Entries are matched by template `label`. Relabeling a template orphans its saved entries,
  and the next save drops them.
- Listener and generator parameters are saved verbatim in plaintext JSON. Any sensitive
  values configured as parameters are written to `persistence.json`.
