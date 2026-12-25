# Built-in Extensions Overview

Consortium ships with bundled plugins and event hooks under `consortium/extensions/`.
Manage them (list, inspect, enable, or disable) using the
[`consortium extension`](../cli-usage/managing-extensions.md) CLI commands.

## Plugins

| Plugin | Label | Enabled by default | Summary |
|--------|-------|--------------------|---------|
| [Auto Updater](plugins/auto-updater.md) | `consortium.plugins.auto_updater_plugin` | No | Checks GitHub for newer releases and pulls updates on confirmation. |
| [Consortium MCP](plugins/consortium-mcp.md) | `consortium.plugins.consortium_mcp` | No | Exposes REST API operations as authenticated MCP tools over Streamable HTTP. |
| [Debug Console](plugins/debug-console.md) | `consortium.plugins.debug_console_plugin` | No | Attaches an interactive Python REPL to the running server terminal. |
| [Persistence](plugins/persistence.md) | `consortium.plugins.persistence_plugin` | Yes | Saves listeners and agent generators on clean shutdown and restores them on startup. |
| [Repository Web UI](plugins/repository-webui.md) | `consortium.plugins.repository_webui` | Yes | Browser-based file manager and previewer for Assets, Artifacts, and Payloads. |

## Event Hooks

| Event Hook | Label | Enabled by default | Summary |
|------------|-------|--------------------|---------|
| [Event Logger Hook](event-hooks/event-logger-hook.md) | `event_logger_hook` | No | Appends framework events to a newline-delimited JSON (JSONL) file. |
| [Webhook Sender](event-hooks/webhook-sender.md) | `consortium.event_hooks.webhook_sender` | Yes | Forwards framework events to Discord, Slack, or generic HTTP POST webhooks. |

## Enabling and disabling

Use `consortium extension enable` or `disable` with the extension's path or unambiguous
short name, then restart the server:

```shell
uv run consortium.py extension enable plugins/consortium_mcp
uv run consortium.py extension disable plugins/persistence
```

When an enabled extension includes a `pyproject.toml`, the server's pre-flight dependency
syncer installs its dependencies automatically on startup.
