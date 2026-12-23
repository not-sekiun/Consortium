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

## Configuration files

The server reads its configuration from JSON files under `data/server`.
See [Configuration precedence](server-configuration.md#configuration-precedence)
for how flags, `CONSORTIUM_DATABASE_URL`, file settings and defaults interact.

| File                    | Purpose                                                       | Reference                                                     |
|-------------------------|---------------------------------------------------------------|---------------------------------------------------------------|
| `server_config.json`    | Socket address, host allow/deny lists, server header, TLS paths, database URL and disabled extension types. | [Server Configuration](server-configuration.md) |
| `logging_config.json`   | Log level, destination, rotation, and retention.              | [Logging](logging.md)                                         |

## Command line options

The server configuration file, logging configuration file, and individual configuration
fields can be overridden at startup with command line flags:

| Flag                       | Description                                                                                |
|----------------------------|--------------------------------------------------------------------------------------------|
| `-s`, `--server-config`    | Path to a custom server configuration file.                                                |
| `-l`, `--logging-config`   | Path to a custom logging configuration file.                                               |
| `-d`, `--debug`            | Raise the log level to `DEBUG` for this run.                                               |
| `-r`, `--reload`           | Restart the server automatically when files under `consortium/extensions` change.          |

### Server configuration overrides

Each option replaces the matching field of `server_config.json` for this run:

| Flag                     | Field                   | Description                                                                                           |
|--------------------------|-------------------------|-------------------------------------------------------------------------------------------------------|
| `--host <address>`       | `local_host`            | Address to bind to.                                                                                   |
| `--port <port>`          | `local_port`            | Port to bind to.                                                                                      |
| `--whitelist <host>`     | `remote_host_whitelist` | Remote host allowed to connect; repeat for each host.                                                 |
| `--blacklist <host>`     | `remote_host_blacklist` | Remote host refused a connection; repeat for each host.                                               |
| `--server-header <val>`  | `server_header`         | Value of the `Server` HTTP response header.                                                           |
| `--ssl-keyfile <path>`   | `ssl_keyfile`           | TLS private key file (relative paths are resolved against the current working directory).             |
| `--ssl-certfile <path>`  | `ssl_certfile`          | TLS certificate file (relative paths are resolved against the current working directory).             |
| `-db`, `--database [URL]`| `database`              | SQLAlchemy async database URL; overrides `CONSORTIUM_DATABASE_URL`. With no URL, uses an in-memory database. |
| `--disable-extensions <type>` | `disabled_extension_types` | Extension type not to load (`plugin`, `event-hook`, `listener`, `agent` or `all`); repeat for each type. |

### In-memory database account

When the server runs against an in-memory database (either selected directly or entered by
fallback), it creates an account with the `ADMIN` role at startup. The username and
password both default to `admin`. Set them in [server_config.json](server-configuration.md)
using the fields below. Each command line flag overrides its corresponding field.
The server ignores these settings on a persistent database and logs a warning if you
pass either flag with one.

| Flag                             | Field                      | Description                                                                                                       |
|----------------------------------|----------------------------|-------------------------------------------------------------------------------------------------------------------|
| `--admin-username <username>`    | `in_memory_admin_username` | Username of the `ADMIN` account created in an in-memory database.                                                 |
| `--admin-password [<password>]`  | `in_memory_admin_password` | Password of that account. With no value, reads the first line of standard input, or prompts twice in a terminal.  |

```shell
uv run consortium.py server -s path/to/server_config.json -l path/to/logging_config.json
uv run consortium.py server --host 127.0.0.1 --port 8443 -db --admin-username ops --admin-password
```
