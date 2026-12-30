# Server Configuration

By default, the server loads its configuration from `data/server/server_config.yaml`. This
file controls the socket address the server binds to, which remote hosts are allowed or
denied, the value sent in the `Server` HTTP header, TLS certificate paths, how long
sessions last, whether remote providers can connect, the SQL database connection, which types of extension are loaded, and
[logging](logging.md). The server never writes to it. Restart the server to apply changes.

The example shows the settings shipped with Consortium. Set `local_host` and `local_port`
to change the address the server listens on.

```yaml hl_lines="2 3" title="data/server/server_config.yaml"
server:
  local_host: 0.0.0.0
  local_port: 9999
  remote_host_whitelist: []
  remote_host_blacklist: []
  server_header: null
  rate_limiting: true
  api_docs: local
  extensions:
    disabled_types: []
    timeouts:
      setup: 60
      start: 30
      stop: 30
      cancel: 30
      teardown: 10
      shutdown: 10
      agent_hook: 10
  ssl:
    keyfile: null
    certfile: null
  sessions:
    lifetime_hours: 24
  grpc:
    enabled: false
    local_host: 127.0.0.1
    local_port: 50051
    heartbeat_timeout_seconds: 30
    max_payload_bytes: 536870912
    ssl:
      keyfile: null
      certfile: null
      client_ca_file: null
    auth:
      mode: none
      token: null
  database:
    url: sqlite+aiosqlite:///data/server/consortium.db
    in_memory_admin:
      username: admin
      password: admin

terminal:
  color: auto

logging:
  level: INFO
  log_file: "data/server/logs/{time}.log"
  rotation: null
  retention: 1
  log_secrets: false
  log_traceback_variables: false
```

!!! warning
    The file is validated on startup. An unknown or misspelt setting, or a value of the
    wrong type, stops the server with an error that names the setting. Quote text that YAML
    would read as something else: a password of only digits has to be written `"123456"`.

The tables show the value the server uses when you omit a setting and supply no
[override](#configuration-precedence). In particular, omitting `server.database.url`
selects an in-memory database. The shipped file selects persistent SQLite.

## `server` section

| Setting                 | Description                                                                           | If omitted |
|-------------------------|---------------------------------------------------------------------------------------|---------------|
| `local_host`            | The local host IP address that the server will bind to.                               | `0.0.0.0`     |
| `local_port`            | The local host port that the server will bind to.                                     | `9999`        |
| `remote_host_whitelist` | IP addresses or subnets, such as `10.0.0.0/8`, allowed to connect over HTTP and WebSockets. Empty allows all. | `[]`          |
| `remote_host_blacklist` | IP addresses or subnets refused a connection over HTTP and WebSockets. | `[]`          |
| `server_header`         | The value sent in the HTTP header `Server` whenever the server responds to a request. | `null`        |
| `rate_limiting`         | Whether to [limit](../server-api/rest-api/limits.md#rate-limits) how often an address can log in and ask for websocket tickets. | `true` |
| `api_docs`              | Who can open the [API docs](#api-docs): `public`, `authorized`, `local` or `none`. | `local` |
| `extensions.disabled_types` | [Extension types](#disabling-extensions) not to load at startup: a list of `plugin`, `event-hook`, `listener`, `agent` and `agent-handler`, or `all`. | `[]` |
| `extensions.timeouts.setup` | Seconds a plugin or event hook has to set up. See [Extension time limits](#extension-time-limits). | `60` |
| `extensions.timeouts.start` | Seconds a plugin, listener or agent generator has to start. | `30` |
| `extensions.timeouts.stop` | Seconds it has to stop when an operator stops it, or when a plugin or event hook is unloaded. | `30` |
| `extensions.timeouts.cancel` | Seconds it has to end once an operator cancels it. | `30` |
| `extensions.timeouts.teardown` | Seconds a plugin or event hook has to tear down. | `10` |
| `extensions.timeouts.shutdown` | Seconds each one has to stop when the server shuts down. | `10` |
| `extensions.timeouts.agent_hook` | Seconds each [agent hook](../framework-api/agents/building-an-agent-profile/agent-hooks.md) has to run. | `10` |
| `ssl.keyfile`           | Path to the TLS private key file. See [HTTPS](#https).                                | `null`        |
| `ssl.certfile`          | Path to the TLS certificate file.                                                     | `null`        |
| `sessions.lifetime_hours` | How many hours after its login a session ends. See [Session lifetime](#session-lifetime). | `24`    |
| `grpc.enabled`          | Whether [remote providers](#remote-providers) can connect.                            | `false`       |
| `grpc.local_host`       | The address that remote providers connect to. Has to be a loopback address if `grpc.auth.mode` is `none`. | `127.0.0.1` |
| `grpc.local_port`       | The port that remote providers connect to.                                            | `50051`       |
| `grpc.heartbeat_timeout_seconds` | Disconnects a provider, or ends its upload, after this many seconds without a message. | `30` |
| `grpc.max_payload_bytes` | The largest payload that a provider can upload, in bytes. An archive counts as it is uploaded, not unpacked. | `536870912` |
| `grpc.ssl.keyfile`      | Path to the TLS private key file for remote providers. Set it together with `grpc.ssl.certfile`. | `null` |
| `grpc.ssl.certfile`     | Path to the TLS certificate file for remote providers.                                | `null`        |
| `grpc.ssl.client_ca_file` | Path to the certificate of the authority that signs the certificates of providers. Only used if `grpc.auth.mode` is `mtls`. | `null` |
| `grpc.auth.mode`        | How [providers authenticate](#authenticating-providers): `none`, `token` or `mtls`.   | `none`        |
| `grpc.auth.token`       | The token that providers send. Only used if `grpc.auth.mode` is `token`.               | `null`        |
| `database.url`          | SQLAlchemy async database URL. See [Database](#database) for storage and startup behaviour. | `null` |
| `database.in_memory_admin.username` | Username of the `ADMIN` account created in an in-memory database.         | `admin`       |
| `database.in_memory_admin.password` | Password of that account. Ignored, like the username, on a persistent database. | `admin` |

### API docs

`server.api_docs` sets who can open Swagger UI (`/docs`), ReDoc (`/redoc`) and the OpenAPI
schema that both read (`/openapi.json`):

| Value        | Who can open them                                                          |
|--------------|----------------------------------------------------------------------------|
| `public`     | Any host, without a login.                                                 |
| `authorized` | Any host that sends the [Bearer token](../server-api/rest-api/authentication.md) of a login, whatever the role of the user. The server's own machine needs one too. |
| `local`      | Only the machine that the server runs on, over a loopback address (`127.0.0.1` or `::1`), without a login. |
| `none`       | No one.                                                                    |

`authorized` suits tools that read `/openapi.json` and can send an `Authorization` header. A
browser does not send one when you open a page, so opening `/docs` or `/redoc` in it gets an
empty `401`. To read the docs in a browser, use `local` or `public`.

`remote_host_whitelist` and `remote_host_blacklist` are checked first, so a host they refuse
cannot open the docs with any value, not even the server's own machine. A request that
`api_docs` refuses gets an empty `401`, as on any path that needs a login, or a `404` if it
has a valid Bearer token.

If the server runs in a Docker container with a published port, requests from the Docker host
do not come from a loopback address, so `local` refuses them.

!!! warning
    `public` shows every endpoint of the server, including those that extensions add, to
    anyone who can reach it, and so reveals that it is a Consortium server. Calling the
    endpoints still needs a login.

## `terminal` section

| Setting | Description | If omitted |
|---------|-------------|------------|
| `color` | `auto` colors the output on a terminal, unless [`NO_COLOR`](../getting-started/environment-variables.md#terminal-output) is set. `always` also colors it in a file or a pipe, such as the logs of a Docker container. `never` turns color off. | `auto` |

`--color` overrides it for one run.

## `logging` section

See [Logging](logging.md).

## Configuration precedence

Read each row from left to right. The first value supplied for a field wins.
Selecting a custom file replaces the default file entirely. The server, client and
harness validate the selected file before applying command line overrides, so an override
cannot correct an invalid file.

| Setting | Sources, highest priority first | If omitted |
|---|---|---|
| Server database | `-db` or `--database` → non-empty `CONSORTIUM_DATABASE_URL` → `server.database.url` in the file | In-memory SQLite |
| Other server settings | [Server flags](server-usage-overview.md#configuration-overrides) → file | Defaults above |
| [Client settings](../client-usage/client-usage-overview.md#configuration-overrides) at startup | Client flags → file | No servers: starts disconnected. Each server needs its four connection settings, and its TLS defaults to off. |
| [Harness settings](../harness-usage/harness-usage-overview.md#configuration-overrides) | Harness flags → file | `llm.provider` and `llm.model` required |

`--server-config`, `--client-config` and `--harness-config` select the file for the
process you start. The database URL is the only setting that an
[environment variable](../getting-started/environment-variables.md) overrides, and the files
cannot refer to environment variables: `${NAME}` is read as plain text. Repeated list flags such as `--whitelist` replace the entire
list in the file. The interactive client's [`session connect`](../client-usage/client-sessions/managing-client-sessions.md#connecting-to-a-server)
has its own rules for what it takes from the configuration.

## Database

The shipped configuration uses a persistent SQLite database at
`data/server/consortium.db` for local development, with no separate database server
required. The path is relative to the working directory. Passing `--database` without
a URL selects in-memory SQLite even if `CONSORTIUM_DATABASE_URL` is set.

The local `account`, `role` and `repo` commands read the environment and server file
independently. They cannot see a `--database` flag passed to a running server and
require a persistent database. Check that both processes use the same database
before making changes.

The database stores accounts, roles, stages, extension data and metadata for all three
repositories. Resource files stay on disk under `data/server/`. Changing databases
can therefore change which files the server recognizes. See
[repository entries](../cli-usage/managing-repositories.md#entries) for how the
server handles missing files.

!!! warning
    When `server.database.url` is `null` or omitted (and no environment or command line override is
    set), or when an in-memory SQLite URL or bare `-db`/`--database` is passed, the server
    runs on an in-memory `sqlite+aiosqlite` database whose data does not persist across
    restarts.
    Because `consortium account` cannot reach an in-memory database, the server creates an
    `ADMIN` account in it at startup (`admin` / `admin` by default, or the account given
    with `server.database.in_memory_admin` in the file, or `--admin-username`
    and `--admin-password`) and logs its username.

!!! warning
    Encryption keys, the private keys of TLS certificates and the secrets of credentials
    are stored in the database **unencrypted**. Anyone who can read the SQLite file, the
    PostgreSQL database or a backup of either can read them. Restrict access to the
    database, and protect its backups in the same way.

If the configured database cannot be reached or set up, the server prints the error and
exits with code 1.

When the server initializes a new persistent database (one that does not yet have a `roles`
table), it seeds the default roles (see
[Roles and Permissions](roles-and-permissions.md#default-roles)) and creates no user
accounts. Default roles are only seeded during this initial setup: individually deleted or
renamed roles are not recreated on subsequent startups. See
[User Accounts](user-accounts.md#creating-the-first-account) to create the first one.

### Using PostgreSQL

The install scripts can set up PostgreSQL for you: run them with
[`--with-postgres`](../scripts/install-sh.md#options), or
[`-WithPostgres`](../scripts/install-ps1.md#options) on Windows. To do it by hand:

1. Install [PostgreSQL](https://www.postgresql.org/download/), then create a role and a
   database in `psql`:

    ```sql
    CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';
    CREATE DATABASE consortium OWNER consortium;
    ```

2. Set the URL in the configuration file, or in `CONSORTIUM_DATABASE_URL`:

    ```yaml title="data/server/server_config.yaml"
    server:
      database:
        url: postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium
    ```

### Task history durability

Agent task records and their event logs are stored in the server's SQL database, so
completed task history survives server restarts **only when a persistent database is
configured** (such as the shipped file-backed SQLite database or PostgreSQL). When the
server runs on the in-memory SQLite fallback, task records and event logs are discarded
when the server stops.

Because agents and task handlers exist only in memory, any tasks that are still `QUEUED`
or `RUNNING` when the server shuts down are stopped and marked `ERRORED`. If the server
crashed, or could not end them in time, they are marked `ERRORED` on the next startup with
a `"Task interrupted by server restart."` event log entry instead. Either way, those tasks
can then be inspected or deleted normally.

!!! warning
    Each persistent database is owned by a **single** running server instance at a time.
    Starting a second server against a database already in use by a live server will run
    startup recovery and mark the running server's in-flight `QUEUED`/`RUNNING` tasks as
    `ERRORED`.

Event logs for ephemeral in-memory extensions (listeners, plugins, event hooks, and agent
generators) are kept in memory for the current server run and mirrored to the server log
stream.

## Disabling extensions

Set `server.extensions.disabled_types` to keep whole types of extension from loading when the
server starts, for example to find out whether a plugin is causing a problem:

```yaml
server:
  extensions:
    disabled_types: [plugin, event-hook]
```

Use `all` instead of a list to load no extensions at all. The server still runs, but
has no listener or agent templates.

- Extensions of a disabled type are not imported, so none of their code runs. This takes
  precedence over `enabled` in their `manifest.json`.
- An extension that depends on one of a disabled type fails to load, and the server logs
  why.
- The third-party dependencies of these extensions are not installed at startup. Ones
  that are already installed stay installed.

To disable types for one run, pass `--disable-extensions` to the server instead, once per
type. It replaces the list in the configuration file:

```shell
uv run consortium.py server --disable-extensions plugin --disable-extensions event-hook
uv run consortium.py server --disable-extensions all
```

To disable a single extension, set `enabled` to `false` in its `manifest.json`.

## Extension time limits

The server gives an extension a limited time for each step, so that one that hangs cannot
hold up the rest. The limits are the same for every extension. Raise one if an extension
you installed needs longer:

```yaml
server:
  extensions:
    timeouts:
      setup: 300
      agent_hook: 15
```

| Limit | Covers | When it runs out |
|---|---|---|
| `setup` | `on_setup()` of a plugin or event hook. | The extension fails to load. |
| `start` | Starting a plugin, listener or agent generator, including a plugin that starts with the server. | The start is cancelled. |
| `stop` | Stopping one of them, and unloading a plugin or event hook. | The stop is reported as failed, or the unload is refused. |
| `cancel` | Ending after an operator cancels it. | The cancel is reported as failed. It still ends as cancelled if it finishes later. |
| `teardown` | `on_teardown()` of a plugin or event hook. | It is cancelled. An unload is refused, and a shutdown goes on. |
| `shutdown` | Each one stopping when the server shuts down. It is also how long the server waits for a start, a load or an event handler that is still under way. | It is cancelled, and has the same time again to end. A load is refused and cleans up after itself. |
| `agent_hook` | Each call to an agent hook's `on_execute()`. | The server logs the timeout and continues with the remaining hooks. A timeout does not deny registration. |

There is no separate limit for loading and unloading. A load is a setup and a start, and an
unload is a stop and a teardown. The time that importing an extension takes is not limited.

Things to know before raising a limit:

- At shutdown, extensions are stopped and torn down one after another, so `shutdown` and
  `teardown` apply to each of them. Docker Compose ends the server after 60 seconds. If you
  raise them, raise `stop_grace_period` in `docker-compose.yml` too.
- The API client gives up on a request after 5 minutes. With `start`, `stop` or `cancel` set
  higher than that, the server carries on but the client no longer sees the result.

These settings have no command line flags.

## Session lifetime

A session ends `server.sessions.lifetime_hours` after its login, however active it is: its
access token and WebSocket connections stop working, and the operator has to log in again. The value can be a fraction, such as `0.5`, and is at most `87600` (ten years). To
change it for one run, pass `--session-lifetime-hours`. Sessions also end when the server
stops.

## Remote providers

A remote provider is an external program, written in any language with gRPC support, that
builds agents, runs listeners, or both for the server. It connects to the server and
registers agent templates or listener templates, which operators use like those of an
extension. Their generators and listeners can only start while the provider is connected.

Install gRPC, which is optional, then enable `server.grpc` in the configuration file or start
the server with `--grpc`:

```shell
uv sync --all-packages --extra grpc
uv run consortium.py server --grpc
```

The server does not start if gRPC is enabled but not installed, or if its port is taken.

To see which providers are connected, use `remote_provider list` in the client or
`GET /api/remote-providers` in the REST API. For details about a specific provider,
including the agent and listener templates it has registered, use
`remote_provider info <provider_id>` or `GET /api/remote-providers/{provider_id}`. A provider
gets a new provider ID each time it connects.

To write a provider, see the
[Remote Providers gRPC API](../server-api/remote-providers-api/remote-providers-grpc-api-overview.md).

### Authenticating providers

By default, `server.grpc.auth.mode` is `none`: any program on the server's machine can
register templates and upload payloads. The server then only accepts a loopback address for
`server.grpc.local_host`.

To connect providers from other machines, choose one of the other modes. Both need TLS, so
set `server.grpc.ssl.keyfile` and `server.grpc.ssl.certfile` too. These are separate from the
files for [HTTPS](#https), but can be the same ones.

=== "token"

    Every provider sends the same token. Make a random one, for example with
    `openssl rand -hex 32`:

    ```yaml
    server:
      grpc:
        enabled: true
        local_host: 0.0.0.0
        ssl:
          keyfile: server.key
          certfile: server.pem
        auth:
          mode: token
          token: "<token>"
    ```

    A provider sends the metadata `authorization: Bearer <token>` with every call. The server
    refuses a call without it with the status `UNAUTHENTICATED`.

=== "mtls"

    Every provider has a TLS certificate of its own:

    ```yaml
    server:
      grpc:
        enabled: true
        local_host: 0.0.0.0
        ssl:
          keyfile: server.key
          certfile: server.pem
          client_ca_file: provider_ca.pem
        auth:
          mode: mtls
    ```

    The server refuses the connection of a provider whose certificate is not signed by
    `client_ca_file`. It accepts every certificate that is, so use an authority that signs
    certificates for providers only.

Providers have to trust the server's certificate, or the authority that signed it.

!!! warning
    `remote_host_whitelist` and `remote_host_blacklist` do not apply to remote providers. Use
    a firewall to limit which hosts can reach `server.grpc.local_port`.

## HTTPS

Set both `server.ssl.keyfile` and `server.ssl.certfile` to serve the REST API over HTTPS and the Events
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
| [Interactive client](../client-usage/client-configuration.md#connecting-over-tls) | `use_tls: true` for the server, or `--tls` | Project root in the file, current working directory for `--tls-ca-file` |
| [Harness](../harness-usage/harness-configuration.md#connecting-over-tls) | `use_tls: true` for the server | Project root |
| [Python client](../server-api/python-client/python-client-overview.md#connecting-over-tls) | `use_tls=True` | Current working directory |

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
uv run consortium.py server -s path/to/custom_server_config.yaml
```

Every setting except the [extension time limits](#extension-time-limits) can also be
overridden from the command line without editing the file (see
[Server Usage Overview](server-usage-overview.md#configuration-overrides)). Relative paths
in the file are resolved against the project root, and those passed to a flag against your
current working directory. A relative path in a SQLite URL is the exception: it is always
resolved against the working directory.
