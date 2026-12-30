# Consortium Golang Eula Agent

Compiled Go Eula agent targeting Windows, macOS, and Linux with cross-compilation across
Go-supported architectures. Communicates over HTTP polling or WebSocket push.

| Property              | Value |
|-----------------------|-------|
| Label                 | `consortium.agents.eula_golang` |
| Agent type            | `eula_multi` |
| Extension path        | `agents/consortium/eula/golang` |
| Enabled by default    | Yes |
| Handler dependency    | `consortium.handlers.eula` |
| Compatible listeners  | `http_consortium`, `ws_consortium` |

## Options

| Option                   | Default        | Description |
|--------------------------|----------------|-------------|
| `remote_host`            | `127.0.0.1`    | Listener host to connect back to. |
| `remote_port`            | `1337`         | Listener port to connect back to. |
| `transport`              | `http`         | Transport protocol: `http` (polling) or `ws` (WebSocket push). |
| `tasks_url_paths`        | `["/tasks"]`   | Task polling endpoints (HTTP transport). |
| `results_url_paths`      | `["/results"]` | Result submission endpoints (HTTP transport). |
| `registration_url_paths` | `["/register"]`| Registration endpoints (HTTP transport). |
| `ws_url_paths`           | `["/ws"]`      | WebSocket endpoints (WebSocket transport). |
| `sleep_time`             | `1.0`          | Base callback interval in seconds (HTTP) or reconnect delay (WebSocket). |
| `sleep_time_jitter`      | `0.5`          | Random variance fraction applied to `sleep_time`. |
| `os`                     | `windows`      | Target OS: `windows`, `linux`, or `darwin`. |
| `arch`                   | `amd64`        | Target `GOARCH` (for example `amd64`, `arm64`, `386`, `arm`). |
| `filename`               | `agent`        | Output binary filename without extension. |
| `extra_headers`          | `User-Agent`   | Additional HTTP headers sent with requests. |
| `debug`                  | `false`        | Enable agent debug logging. |
| `capabilities`           | All enabled    | Per-capability toggles; disabled capabilities are excluded via Go build tags. |

## Notes

- Building requires a Go toolchain available on the server's `PATH`.
