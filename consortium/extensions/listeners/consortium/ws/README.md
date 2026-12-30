# Consortium WebSocket Listener

Push-based WebSocket listener maintaining persistent agent connections over JSON and binary
frames, with optional HTTP GET payload staging.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.listeners.ws_consortium` |
| Listener type      | `ws_consortium` |
| Extension path     | `listeners/consortium/ws` |
| Enabled by default | Yes |

## Options

| Option                      | Default      | Description |
|-----------------------------|--------------|-------------|
| `local_host`                | `0.0.0.0`    | Interface address to bind to. |
| `local_port`                | `1337`       | TCP port to listen on. |
| `ws_url_paths`              | `["/ws"]`    | URL paths accepting WebSocket upgrades. |
| `heartbeat`                 | `30.0`       | Seconds between WebSocket ping frames for dead-peer detection (`0` disables). |
| `enable_staging`            | `false`      | Serve registered stages over HTTP GET. |
| `staging_url_path_prefixes` | `["/stage"]` | URL path prefixes used when staging is enabled. |

## Lost connections

An agent that reconnects registers as a new agent. When its connection ends, the listener
therefore deregisters it, and its unfinished tasks end as `ERRORED`. A connection that is
lost without being closed is noticed after one and a half `heartbeat` intervals.

## Compatibility

Compatible with any agent declaring `ws_consortium` (including both bundled Eula agents
when `transport` is set to `ws`).
