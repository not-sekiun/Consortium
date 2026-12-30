# Server Usage Overview

The Consortium server is the core of the framework. It hosts the services that operate on
the framework primitives and exposes them to clients over a REST API and an Events
WebSocket API. Operators drive the server through the [client](../client-usage/client-usage-overview.md).

## Launching the server

Start the server from the project root:

```shell
uv run consortium.py server
```

By default the server binds to the socket address `0.0.0.0:9999`, and any client with a
valid user account can then connect. Make sure the server is running before starting a
client.

## Configuration file

The server reads its configuration from `data/server/server_config.yaml`:

| Section   | Purpose                                                       | Reference                                                     |
|-----------|---------------------------------------------------------------|---------------------------------------------------------------|
| `server`  | Socket address, host allow/deny lists, server header, TLS paths, session lifetime, remote providers, database, and the types and time limits of extensions. | [Server Configuration](server-configuration.md#server-section) |
| `terminal` | Color of the output. | [Server Configuration](server-configuration.md#terminal-section) |
| `logging` | Log level, destination, rotation, and retention.              | [Logging](logging.md)                                         |

See [Configuration precedence](server-configuration.md#configuration-precedence)
for how flags, `CONSORTIUM_DATABASE_URL`, file settings and defaults interact.

## Command line options

| Flag                       | Description                                                                                |
|----------------------------|--------------------------------------------------------------------------------------------|
| `-s`, `--server-config`    | Path to a custom server configuration file.                                                |
| `-r`, `--reload`           | Restart the server automatically when files under `consortium/extensions` change.          |

### Configuration overrides

Every setting in the configuration file, except the
[extension time limits](server-configuration.md#extension-time-limits), has a flag that
replaces it for this run. Relative paths are resolved against the current working
directory. `none` stands for `null` in the flags that accept it.

| Flag                     | Setting                        | Description                                                                                    |
|--------------------------|--------------------------------|------------------------------------------------------------------------------------------------|
| `--host <address>`       | `server.local_host`            | Address to bind to.                                                                            |
| `--port <port>`          | `server.local_port`            | Port to bind to.                                                                               |
| `--whitelist <host>`     | `server.remote_host_whitelist` | IP address or subnet allowed to connect; repeat for each.                                        |
| `--blacklist <host>`     | `server.remote_host_blacklist` | IP address or subnet refused a connection; repeat for each.                                      |
| `--server-header <val>`  | `server.server_header`         | Value of the `Server` HTTP response header.                                                    |
| `--rate-limiting`, `--no-rate-limiting` | `server.rate_limiting` | [Limit](../server-api/rest-api/limits.md#rate-limits) how often an address can log in and ask for websocket tickets. |
| `--api-docs <access>`    | `server.api_docs`              | Who can open the [API docs](server-configuration.md#api-docs): `public`, `authorized`, `local` or `none`. |
| `--disable-extensions <type>` | `server.extensions.disabled_types` | Extension type not to load (`plugin`, `event-hook`, `listener`, `agent`, `agent-handler` or `all`); repeat for each type. |
| `--ssl-keyfile <path>`   | `server.ssl.keyfile`           | TLS private key file, or `none`.                                                               |
| `--ssl-certfile <path>`  | `server.ssl.certfile`          | TLS certificate file, or `none`.                                                               |
| `--session-lifetime-hours <hours>` | `server.sessions.lifetime_hours` | End a session this many hours after its login.                                     |
| `--grpc`, `--no-grpc`    | `server.grpc.enabled`          | Let [remote providers](server-configuration.md#remote-providers) connect.                      |
| `--grpc-host <address>`  | `server.grpc.local_host`       | Address that remote providers connect to.                                                      |
| `--grpc-port <port>`     | `server.grpc.local_port`       | Port that remote providers connect to.                                                         |
| `--grpc-heartbeat-timeout-seconds <seconds>` | `server.grpc.heartbeat_timeout_seconds` | Disconnect a remote provider that sends nothing for this long. |
| `--grpc-max-payload-bytes <bytes>` | `server.grpc.max_payload_bytes` | Largest payload that a remote provider can upload.                                  |
| `--grpc-ssl-keyfile <path>` | `server.grpc.ssl.keyfile`   | TLS private key file for remote providers, or `none`.                                          |
| `--grpc-ssl-certfile <path>` | `server.grpc.ssl.certfile` | TLS certificate file for remote providers, or `none`.                                          |
| `--grpc-ssl-client-ca-file <path>` | `server.grpc.ssl.client_ca_file` | Certificate of the authority that signs the certificates of remote providers, or `none`. |
| `--grpc-auth-mode <mode>` | `server.grpc.auth.mode`       | How [remote providers authenticate](server-configuration.md#authenticating-providers): `none`, `token` or `mtls`. |
| `--grpc-auth-token <token>` | `server.grpc.auth.token`    | Token that remote providers send with the auth mode `token`, or `none`. Visible in shell history and process listings. |
| `-db`, `--database [URL]`| `server.database.url`          | SQLAlchemy async database URL; overrides `CONSORTIUM_DATABASE_URL`. With no URL, uses an in-memory database. |
| `--admin-username <username>`   | `server.database.in_memory_admin.username` | Username of the `ADMIN` account created in an in-memory database.           |
| `--admin-password [<password>]` | `server.database.in_memory_admin.password` | Password of that account. With no value, reads the first line of standard input, or prompts twice in a terminal. |
| `--color <when>`         | `terminal.color`               | `auto`, `always` or `never`.                                                                   |

The flags for the `logging` section are listed in [Logging](logging.md#command-line-flags).

### In-memory database account

When the server runs against an in-memory database, it creates an account with the
`ADMIN` role at startup. The username and password both default to `admin`. Set them under `server.database.in_memory_admin` in the
[configuration file](server-configuration.md), or with `--admin-username` and
`--admin-password`. The server ignores these settings on a persistent database and logs a
warning if you pass either flag with one.

```shell
uv run consortium.py server -s path/to/server_config.yaml --log-level WARNING
uv run consortium.py server --host 127.0.0.1 --port 8443 -db --admin-username ops --admin-password
```
