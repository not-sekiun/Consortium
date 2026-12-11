# Persistent Agent Generators Plugin

Saves the agent generators that exist when the server shuts down and recreates them on
the next startup.

- Label: `consortium.plugins.persistent_agent_generators_plugin`
- Autostart: yes
- Enabled by default: yes

## What it does

The plugin subscribes to the server's `STOP_SERVER` and `START_SERVER` events in
`on_setup()` and unsubscribes in `on_teardown()`. It acts on those events only while it
is running.

On `STOP_SERVER`, which the server emits before it stops any agent generator, the plugin
walks `services.agent_generators_service.get_all_agent_generators()` and writes each
generator to `persistent_agent_generators.json` in the plugin's root directory, grouped
by the label of the agent template that created it:

```json
{
    "consortium.agent_templates.http_agent": [
        {
            "name": "windows-http",
            "description": "HTTP agent generator for Windows targets",
            "parameters": {"callback_host": "10.0.0.1"}
        }
    ]
}
```

On `START_SERVER` it reads that file back and recreates each generator from the matching
agent template with the saved name, description and parameters.

A missing or empty file means no generators to restore. Nothing the plugin does on
`START_SERVER` can stop the server from starting. Each of these is logged and skipped:

- an agent template that no longer exists (renamed or removed profile)
- an entry that is not an object with all three fields above
- a generator that fails to be created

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

Enabled by default via `manifest.json`. Nothing else is required: create agent
generators as usual and they will come back after a restart.

To reset persistence, stop the server and either delete
`persistent_agent_generators.json` or write `{}` into it.

## Notes

- Unlike [persistent_listeners](../persistent_listeners/README.md), no run state is
  tracked. Generators are only recreated, never started.
- The snapshot is taken only during a clean shutdown. If the process is killed, the
  file keeps whatever was written at the previous clean shutdown.
- Generators are restored only when the server starts. If the plugin is loaded or
  reloaded while the server runs, it neither restores nor saves until the next restart.
  If it is unloaded, the next shutdown saves nothing. Either way the file keeps what was
  saved before.
- Generators are matched by template label, so relabelling an agent template orphans its
  saved entries.
- Generator parameters are stored verbatim in plaintext JSON. Anything sensitive passed
  as a generator parameter ends up in this file.
