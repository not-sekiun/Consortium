# Built-in Extensions Overview

Consortium ships with bundled listeners, agents, agent handlers, plugins, and event hooks
under `consortium/extensions/`. Manage them (list, inspect, enable, or disable) using the
[`consortium extension`](../cli-usage/managing-extensions.md) CLI commands.

## Listeners

| Listener | Label | Enabled by default | Summary |
|----------|-------|--------------------|---------|
| [Consortium HTTP Listener](listeners/http-listener.md) | `consortium.listeners.http_consortium` | Yes | Polling-based HTTP listener with a JSON protocol and optional HTTP GET staging. |
| [Consortium WebSocket Listener](listeners/ws-listener.md) | `consortium.listeners.ws_consortium` | Yes | Push-based WebSocket listener over persistent JSON and binary frames with optional staging. |

## Agents

| Agent | Label | Enabled by default | Summary |
|-------|-------|--------------------|---------|
| [Consortium Python Eula Agent](agents/eula-python.md) | `consortium.agents.eula_python` | Yes | Pure-Python Eula agent (Python 3.6+) supporting HTTP and WebSocket transports. |
| [Consortium Golang Eula Agent](agents/eula-golang.md) | `consortium.agents.eula_golang` | Yes | Cross-compiled Go Eula agent for Windows, macOS, and Linux over HTTP or WebSocket. |

## Agent Handlers

| Agent Handler | Label | Enabled by default | Summary |
|---------------|-------|--------------------|---------|
| [Consortium Eula Agent Handler](agent-handlers/eula-handler.md) | `consortium.handlers.eula` | Yes | Shared capability and command handler for all `eula_multi` agents. |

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
| [Webhook Sender](event-hooks/webhook-sender.md) | `consortium.event_hooks.webhook_sender` | No | Forwards framework events to Discord, Slack, or generic HTTP POST webhooks. |

## Enabling and disabling

Use `consortium extension enable` or `disable` with the extension's path or unambiguous
short name, then restart the server:

```shell
uv run consortium.py extension enable plugins/consortium_mcp
uv run consortium.py extension disable plugins/persistence
```

When an enabled extension includes a `pyproject.toml`, the server's pre-flight dependency
syncer installs its dependencies automatically on startup.
