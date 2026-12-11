# Persistent Listeners Plugin

Saves the listeners that exist when the server shuts down and recreates them on the
next startup.

- Label: `consortium.plugins.persistent_listeners_plugin`
- Autostart: yes
- Enabled by default: yes

## What it does

The plugin subscribes to the server's `STOP_SERVER` and `START_SERVER` events in
`on_setup()` and unsubscribes in `on_teardown()`. It acts on those events only while it
is running.

On `STOP_SERVER`, which the server emits before it stops any listener, the plugin walks
`services.listeners_service.get_all_listeners()` and writes each listener, and whether it
is running, to `persistent_listeners.json` in the plugin's root directory, grouped by the
label of the listener template that created it:

```json
{
    "consortium.listener_templates.http_listener": [
        {
            "previously_running": true,
            "name": "primary-http",
            "description": "Main HTTP listener",
            "parameters": {"port": 8080}
        }
    ]
}
```

On `START_SERVER` it reads that file back and, for each entry, recreates the listener
from the matching listener template with the saved name, description and parameters.
Entries with `"previously_running": true` are also started; the rest are only created.

A missing or empty file means no listeners to restore. Nothing the plugin does on
`START_SERVER` can stop the server from starting. Each of these is logged and skipped:

- a listener template that no longer exists (renamed or removed profile)
- an entry that is not an object with all four fields above, `previously_running`
  being `true` or `false`
- a listener that fails to be created

A listener that is created but fails to start stays created, so you can start it by hand.

The file is only ever replaced after a restore has finished at this server start. If
the file cannot be read (invalid JSON, for example), nothing is restored and the file is
left alone, so you can fix it. The same goes for a startup that fails before
`START_SERVER` or is cut short during the restore. A failed save is logged and leaves
the previous file in place. The file is replaced in one step, so a
crash mid-write never leaves it half-written.

The plugin autostarts and stays `RUNNING` until it is stopped, waiting for those events.
While it is stopped it neither restores nor saves, so stopping it before a shutdown
leaves the file as it was. To turn persistence off for good, disable the plugin in
`manifest.json`.

## Usage

Enabled by default via `manifest.json`. Nothing else is required: create and start
listeners as usual and they will come back after a restart.

To reset persistence, stop the server and either delete `persistent_listeners.json` or
write `{}` into it.

## Notes

- The snapshot is taken only during a clean shutdown. If the process is killed, the
  file keeps whatever was written at the previous clean shutdown.
- Listeners are restored only when the server starts. If the plugin is loaded or
  reloaded while the server runs, it neither restores nor saves until the next restart.
  If it is unloaded, the next shutdown saves nothing. Either way the file keeps what was
  saved before.
- Listeners are matched by template label, so relabelling a listener template orphans
  its saved entries.
- Listener parameters are stored verbatim in plaintext JSON. Anything sensitive passed
  as a listener parameter ends up in this file.
