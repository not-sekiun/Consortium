# Project Setup

This guide builds a complete plugin step by step. The plugin we will write is an
**Agent Report Plugin**: a background extension that queries the framework every N
seconds for the current list of registered agents and logs a formatted summary. By the
time we reach [Complete Plugin Example](complete-plugin-example.md), it will demonstrate
every major plugin concept.

!!! tip "Scaffold it instead"

    Rather than creating these files by hand, you can generate a ready-to-edit plugin
    (directory, `manifest.json`, and a commented `plugin.py`) with
    `consortium extension create plugin <name>` (see
    [Managing Extensions](../../../cli-usage/managing-extensions.md#creating-an-extension)).
    This guide is still worth reading to understand what the
    generated files do.

## Setting up the project files

Create a directory for the plugin under `consortium/extensions/plugins/`:

```
consortium/extensions/plugins/agent_report/
├── manifest.json
├── plugin.py
└── config.json
```

`manifest.json` points the extension loader at the plugin class. The entry point format
is `<module>:<class>`. The class must be named `Plugin` by convention:

```json
{
  "entry_point": "plugin:Plugin",
  "enabled": true,
  "type": "plugin"
}
```

`config.json` will hold the reporting interval (the plugin will load this at startup):

```json
{
  "interval_seconds": 30
}
```

Continue to [Plugin Metadata](plugin-metadata.md) to declare the plugin class itself.
