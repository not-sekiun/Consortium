# Server Configuration

By default, the server loads its configuration from `data/server/server_config.json`. This
file controls the socket address the server binds to, which remote hosts are allowed or
denied, the value sent in the `Server` HTTP header, TLS certificate paths, the SQL
database connection, and which types of extension are loaded.

The example shows the file shipped with Consortium. Set `local_host` and `local_port`
to change the address the server listens on.

!!! warning
    `server_config.json` is validated with Pydantic on startup. The `local_port` field
    expects an integer: numeric strings such as `"9999"` are coerced to `int`, while
    non-integer values such as `"http"` or `9999.5` fail validation with an error.

```json hl_lines="2 3" title="server_config.json"
{
    "local_host": "0.0.0.0",
    "local_port": 9999,
    "remote_host_whitelist": [],
    "remote_host_blacklist": [],
    "server_header": null,
    "ssl_keyfile": null,
    "ssl_certfile": null,
    "database": "sqlite+aiosqlite:///data/server/consortium.db",
    "disabled_extension_types": []
}
```

The table shows the value the server uses when you omit a field and supply no
[override](#configuration-precedence). In particular, omitting `database` selects
an in-memory database. The shipped file selects persistent SQLite.

| Field                   | Description                                                                           | If omitted |
|-------------------------|---------------------------------------------------------------------------------------|---------------|
| `local_host`            | The local host IP address that the server will bind to.                               | `"0.0.0.0"`   |
| `local_port`            | The local host port that the server will bind to.                                     | `9999`        |
| `remote_host_whitelist` | Remote IP addresses allowed to connect, over HTTP and WebSockets. Empty allows all.   | `[]`          |
| `remote_host_blacklist` | Remote IP addresses refused a connection, over HTTP and WebSockets.                   | `[]`          |
| `server_header`         | The value sent in the HTTP header `Server` whenever the server responds to a request. | `null`        |
| `ssl_keyfile`           | Path to the TLS private key file.                                                     | `null`        |
| `ssl_certfile`          | Path to the TLS certificate file.                                                     | `null`        |
| `database`              | SQLAlchemy async database URL. See [Database](#database) for storage and fallback behaviour. | `null` |
| `in_memory_admin_username` | Username of the `ADMIN` account created in an in-memory database.                   | `"admin"`     |
| `in_memory_admin_password` | Password of that account. Ignored, like the username, on a persistent database.     | `"admin"`     |
| `disabled_extension_types` | Extension types not to load at startup: a list of `plugin`, `event-hook`, `listener` and `agent`, or `"all"`. | `[]` |

## Configuration precedence

Read each row from left to right. The first value supplied for a field wins.
Selecting a custom file replaces the default file entirely. The server and client
validate the selected file before applying command line overrides, so an override
cannot correct an invalid file.

| Setting | Sources, highest priority first | If omitted |
|---|---|---|
| Server database | `-db` or `--database` → non-empty `CONSORTIUM_DATABASE_URL` → `database` in the server file | In-memory SQLite |
| Other server settings | [Server flags](server-usage-overview.md#server-configuration-overrides) → server file | Defaults above |
| [Client connection](../client-usage/client-usage-overview.md#launching-the-client) at startup | Client flags → client file | Four fields required. TLS defaults to off. |
| [Log level](logging.md) for either process | `--debug` forces `DEBUG` → `level` in that process's logging file | `INFO` |

`--server-config`, `--client-config` and `--logging-config` select files for the
process you start. Repeated list flags such as `--whitelist` replace the entire
list in the file. The interactive client's [`session connect`](../client-usage/client-sessions/managing-client-sessions.md#connecting-to-a-server)
has its own rules for when it reads a file.

## Database

The shipped configuration uses a persistent SQLite database at
`data/server/consortium.db` for local development, with no separate database server
required. The path is relative to the working directory. Passing `--database` without
a URL selects in-memory SQLite even if `CONSORTIUM_DATABASE_URL` is set.

The local `account`, `role` and `repo` commands read the environment and server file
independently. They cannot see a `--database` flag passed to a running server and
require a persistent database. Check that both processes use the same database
before making changes.

The database stores accounts, roles, extension data and metadata for all three
repositories. Resource files stay on disk under `data/server/`. Changing databases
can therefore change which files the server recognizes. See
[repository entries](../cli-usage/managing-repositories.md#entries) for how the
server handles missing files at startup.

!!! warning
    When `database` is `null` or omitted (and no environment or command line override is
    set), when an in-memory SQLite URL or bare `-db`/`--database` is passed, or when
    connecting to or initializing the configured database fails, the server runs on an
    in-memory `sqlite+aiosqlite` database whose data does not persist across restarts.
    Because `consortium account` cannot reach an in-memory database, the server creates an
    `ADMIN` account in it at startup (`admin` / `admin` by default, or the account given
    with `in_memory_admin_username` and `in_memory_admin_password`, or `--admin-username`
    and `--admin-password`) and logs its username.

    An incompatible database schema from an earlier version (such as the old plaintext
    `password` column in `user_accounts`) is an exception to this fallback: startup fails
    with `IncompatibleDatabaseSchemaError` rather than silently starting on an empty
    in-memory database. See [Password storage](user-accounts.md#password-storage).

When the server initializes a new persistent database (one that does not yet have a `roles`
table), it seeds the default roles (see
[Roles and Permissions](roles-and-permissions.md#default-roles)) and creates no user
accounts. Default roles are only seeded during this initial setup: individually deleted or
renamed roles are not recreated on subsequent startups. See
[User Accounts](user-accounts.md#creating-the-first-account) to create the first one.

## Disabling extensions

Set `disabled_extension_types` to keep whole types of extension from loading when the
server starts, for example to find out whether a plugin is causing a problem:

```json
"disabled_extension_types": ["plugin", "event-hook"]
```

Use `"all"` instead of a list to load no extensions at all. The server still runs, but
has no listener or agent templates.

- Extensions of a disabled type are not imported, so none of their code runs. This takes
  precedence over `enabled` in their `manifest.json`.
- An extension that depends on one of a disabled type fails to load, and the server logs
  why.
- The third-party dependencies of these extensions are not installed at startup. Ones
  that are already installed stay installed.

To disable types for one run, pass `--disable-extensions` to the server instead, once per
type. It replaces the field in the configuration file:

```shell
uv run consortium.py server --disable-extensions plugin --disable-extensions event-hook
uv run consortium.py server --disable-extensions all
```

To disable a single extension, set `enabled` to `false` in its `manifest.json`.

## HTTPS

Set both `ssl_keyfile` and `ssl_certfile` to serve the REST API over HTTPS and the Events
WebSocket API over WSS. Both default to `null`, which serves plain HTTP and WS. Paths
may be absolute or relative; relative paths are resolved against the project root,
regardless of the directory from which the server is started.
Configured TLS paths must point to existing files and are validated when the configuration
is loaded.

If you have no certificate from a certificate authority, make a self-signed one. List every
name and address that clients connect to in `subjectAltName`: a client refuses a certificate
that does not name the address it connected to.

```shell
openssl req -x509 -newkey rsa:4096 -nodes -days 365 -keyout server.key -out server.pem -subj "/CN=c2.example.com" -addext "subjectAltName=DNS:c2.example.com,IP:10.0.0.5"
```

### Connecting clients

Clients do not detect HTTPS. Enable TLS in each client before the first login.
Setting `tls_ca_file` alone does not enable TLS.

| Client | Enable TLS | Relative `tls_ca_file` paths start at |
|---|---|---|
| [Interactive client](../client-usage/client-usage-overview.md#connecting-over-tls) | `"use_tls": true` or `--tls` | Project root in JSON, current working directory for `--tls-ca-file` |
| [Harness](../harness-usage/configuration.md#servers-section-optional) | `use_tls: true` for the server | Directory containing the YAML file |
| [Python client](../server-api/python-client.md#connecting-over-tls) | `use_tls=True` | Current working directory |

Leave `tls_ca_file` unset to use the system trust store. For a private certificate
authority (CA), use its CA certificate bundle. For a self-signed certificate, use a
copy of the public certificate (`server.pem` above). Never copy the private key
(`server.key`) off the server.

!!! warning
    A client that is not set to use TLS sends its username and password unencrypted before
    the connection to an HTTPS server fails. Turn TLS on in the client before its first
    login. If a client has tried to log in without it over a network you do not trust,
    change that account's password.

## Custom configuration and command line overrides

To load a server configuration file from a different location, use the `-s`/`--server-config`
flag when starting the server.

```shell
uv run consortium.py server -s path/to/custom_server_config.json
```

Individual fields of `server_config.json` can also be overridden from the command line
without editing the file (see
[Server Usage Overview](server-usage-overview.md#command-line-options)). Relative paths
passed to `--ssl-keyfile` and `--ssl-certfile` are resolved against your current working
directory rather than the project root.
