# Consortium HTTP Listener

Polling-based HTTP listener communicating with agents over a JSON protocol, with optional
HTTP GET payload staging.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.listeners.http_consortium` |
| Listener type      | `http_consortium` |
| Extension path     | `listeners/consortium/http` |
| Enabled by default | Yes |

## Options

| Option                      | Default       | Description |
|-----------------------------|---------------|-------------|
| `local_host`                | `0.0.0.0`     | Interface address to bind to. |
| `local_port`                | `1337`        | TCP port to listen on. |
| `tasks_url_paths`           | `["/tasks"]`  | URL paths where agents poll for queued tasks. |
| `results_url_paths`         | `["/results"]`| URL paths where agents submit task results. |
| `registration_url_paths`    | `["/register"]`| URL paths where new agents register. |
| `enable_staging`            | `false`       | Serve registered stages over HTTP GET. |
| `staging_url_path_prefixes` | `["/stage"]`  | URL path prefixes used when staging is enabled. |

All task, result, and registration URL paths must be mutually unique.

## Compatibility

Compatible with any agent declaring `http_consortium` (including both bundled Eula agents
when `transport` is set to `http`).
