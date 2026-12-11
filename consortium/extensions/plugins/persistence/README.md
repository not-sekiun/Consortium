# Persistence Plugin

Saves the listeners and agent generators that exist when the server shuts down, and
recreates them on the next startup. Listeners that were running are started again.

- Label: `consortium.plugins.persistence_plugin`
- Autostart: yes
- Enabled by default: yes

## What it does

The plugin subscribes to the server's `STOP_SERVER` and `START_SERVER` events in
`on_setup()` and unsubscribes in `on_teardown()`. It acts on those events only while it
is running.

On `STOP_SERVER`, which the server emits before it stops anything, the plugin writes
every listener, and whether it is running, and every agent generator to
`persistence.json` in the plugin's root directory. Each section groups its entries by
the label of the template that created them:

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

On `START_SERVER` it reads that file back and recreates each entry from the matching
template with the saved name, description and parameters: listeners first, then agent
generators. Listeners saved with `"previously_running": true` are also started; the rest
are only created. Agent generators are only created.

A missing or empty file, or a missing section, means nothing to restore. Nothing the
plugin does on `START_SERVER` can stop the server from starting. Each of these is logged
and skipped:

- a template that no longer exists (renamed or removed profile)
- an entry that is not an object with all the fields above, `previously_running` being
  `true` or `false`
- a listener or agent generator that fails to be created

A listener that is created but fails to start stays created, so you can start it by hand.

If the templates of one kind cannot be looked up, none of that kind is restored, the
other kind still is, and the next save writes that section back as it was.

The file is only ever replaced after a restore has finished at this server start. If
the file cannot be read (invalid JSON, an unknown section, or a section that does not
map labels to lists, for example), nothing is restored and the file is left alone, so
you can fix it. The same goes for a startup that fails before `START_SERVER` or is cut
short during the restore. A failed save is logged and leaves the previous file in place.
The file is replaced in one step, so a crash mid-write never leaves it half-written.

The plugin autostarts and stays `RUNNING` until it is stopped, waiting for those events.
While it is stopped it neither restores nor saves, so stopping it before a shutdown
leaves the file as it was. To turn persistence off for good, disable the plugin in
`manifest.json`.

## Usage

Enabled by default via `manifest.json`. Nothing else is required: create and start
listeners and create agent generators as usual, and they will come back after a restart.

To reset persistence, stop the server and either delete `persistence.json` or write `{}`
into it.

## Notes

- The snapshot is taken only during a clean shutdown. If the process is killed, the
  file keeps whatever was written at the previous clean shutdown.
- Everything is restored only when the server starts. If the plugin is loaded or
  reloaded while the server runs, it neither restores nor saves until the next restart.
  If it is unloaded, the next shutdown saves nothing. Either way the file keeps what was
  saved before.
- Entries are matched by template label, so relabelling a template orphans its saved
  entries, and the next save drops them.
- Parameters are stored verbatim in plaintext JSON. Anything sensitive passed as a
  listener or agent generator parameter ends up in this file.
