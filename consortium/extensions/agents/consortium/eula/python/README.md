# Consortium Python Eula Agent

Pure-Python Eula agent supporting Python 3.6+ with zero external runtime dependencies.
Communicates over HTTP polling or WebSocket push and can be generated as a script, a
one-liner, or a PyInstaller executable.

| Property              | Value |
|-----------------------|-------|
| Label                 | `consortium.agents.eula_python` |
| Agent type            | `eula_multi` |
| Extension path        | `agents/consortium/eula/python` |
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
| `format`                 | `script`       | Output format: `script`, `executable` (PyInstaller), or `oneliner`. |
| `filename`               | `agent`        | Output filename without extension. |
| `extra_headers`          | `User-Agent`   | Additional HTTP headers sent with requests. |
| `minify`                 | `false`        | Strip comments and whitespace from generated script output. |
| `debug`                  | `false`        | Enable agent debug logging. |
| `capabilities`           | All enabled    | Per-capability toggles; disabled capabilities are omitted from the build. |

## Notes

- `format: executable` freezes the agent with PyInstaller on the host platform and does not
  cross-compile.
