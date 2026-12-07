# Server Configuration

By default, the server loads its configuration from `data/server/server_config.json`. This
file controls the socket address the server binds to, which remote hosts are allowed or
denied, the value sent in the `Server` HTTP header, TLS certificate paths, and the SQL
database connection.

Change the `local_host` and `local_port` fields to specify the socket address the server
should bind to.

!!! warning
    The `local_port` field must be an **integer**. Passing a **string** (e.g. `"9999"`)
    will result in an error.

```json hl_lines="2 3" title="server_config.json"
{
    "local_host": "0.0.0.0",
    "local_port": 9999,
    "remote_host_whitelist": [],
    "remote_host_blacklist": [],
    "server_header": null,
    "ssl_keyfile": null,
    "ssl_certfile": null,
    "database": "postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium"
}
```

| Field                   | Description                                                                           | Default Value |
|-------------------------|---------------------------------------------------------------------------------------|---------------|
| `local_host`            | The local host IP address that the server will bind to.                               | `"0.0.0.0"`   |
| `local_port`            | The local host port that the server will bind to.                                     | `9999`        |
| `remote_host_whitelist` | A list of remote IP addresses that are allowed to connect to the server.              | `[]`          |
| `remote_host_blacklist` | A list of remote IP addresses that are not allowed to connect to the server.          | `[]`          |
| `server_header`         | The value sent in the HTTP header `Server` whenever the server responds to a request. | `null`        |
| `ssl_keyfile`           | Path to the TLS private key file.                                                     | `null`        |
| `ssl_certfile`          | Path to the TLS certificate file.                                                     | `null`        |
| `database`              | SQLAlchemy async database URL, overridden by a non-empty `CONSORTIUM_DATABASE_URL`.   | `null` when omitted; the shipped file uses the PostgreSQL URL above. |

## Database

The shipped configuration connects to PostgreSQL at `127.0.0.1:5432`, using `consortium`
as the role, password, and database name. A non-empty `CONSORTIUM_DATABASE_URL`
environment variable takes precedence over the `database` field, including when a custom
configuration file is selected with `--server-config`.

!!! warning
    When `database` is `null` or omitted (and no environment override is set), or connecting
    to or initializing the configured database fails, the server logs a warning and falls
    back to an in-memory `sqlite+aiosqlite` database. Its data does not persist across
    restarts. Like any new database it holds the default roles and no user accounts, and
    `consortium account` cannot reach it to create one, so nobody can log in.

When the server creates a new database it adds the default roles (see
[Roles and Permissions](roles-and-permissions.md#default-roles)) and no user accounts. See
[User Accounts](user-accounts.md#creating-the-first-account) to create the first one.

## HTTPS

Set both `ssl_keyfile` and `ssl_certfile` to serve the REST API over HTTPS and the Events
WebSockets API over WSS. Both default to `null`, which serves plain HTTP and WS. Paths
may be absolute or relative; relative paths are resolved against the project root,
regardless of the directory from which the server is started.
Configured TLS paths must point to existing files and are validated when the configuration
is loaded.

## Custom configuration file

To load a server configuration file from a different location, use the `-s/--server-config`
flag when starting the server.

```shell
uv run consortium.py server -s path/to/custom_server_config.json
```
