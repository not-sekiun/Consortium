# Client Configuration

By default, the client loads its configuration from `data/client/client_config.yaml`. This
file controls which servers the client can log in to, how its output is drawn, logging and
the aliases that are always there. The client never writes to it. Restart the client to apply
changes.

The example shows the settings shipped with Consortium. The installer may have replaced the
credentials when it created your account. Set `username` and `password` to log in with
another one.

```yaml hl_lines="5 6" title="data/client/client_config.yaml"
servers:
  local:
    remote_host: 127.0.0.1
    remote_port: 9999
    username: admin
    password: admin
    use_tls: false
    tls_ca_file: null

terminal:
  color: auto
  symbols: auto

logging:
  level: INFO
  log_file: "data/client/logs/{time}.log"
  rotation: null
  retention: 1
  log_traceback_variables: false

aliases:
  local:
    "?": help
    "!": exec
  global: {}
```

!!! warning
    The file is validated on startup. An unknown or misspelt setting, or a value of the
    wrong type, stops the client with an error that names the setting. Quote text that YAML
    would read as something else: a password of only digits has to be written `"123456"`.

The tables show the value the client uses when you omit a setting and supply no
[override](#custom-configuration-and-command-line-overrides).

## `servers` section

Any number of servers, each under a name you choose. Start a name with an ASCII letter or
digit. The remaining characters can be ASCII letters, digits, `_`, `.` or `-`. The
[harness](../harness-usage/harness-configuration.md#servers-section) has a list of its own in
the same format.

| Setting       | Description                                                                 | If omitted |
|---------------|-----------------------------------------------------------------------------|------------|
| `remote_host` | Server hostname or IP address.                                              | Required   |
| `remote_port` | Server port.                                                                | Required   |
| `username`    | Account username.                                                           | Required   |
| `password`    | Account password.                                                           | Required   |
| `use_tls`     | Whether to connect over HTTPS and WSS. See [Connecting over TLS](#connecting-over-tls). | `false` |
| `tls_ca_file` | Path to a PEM file of the certificates to trust in place of the system's.   | `null`     |

The client logs in to the first server at startup, or to the one named with `--server`. It
does not try the next one if that fails. Without any servers it starts in
[disconnected mode](client-sessions/managing-client-sessions.md).

```yaml title="data/client/client_config.yaml"
servers:
  local:                  # logged in to at startup, as it is the first
    remote_host: 127.0.0.1
    remote_port: 9999
    username: admin
    password: admin
  production:             # `--server production`, or `session connect production`
    remote_host: 10.0.0.5
    remote_port: 9999
    username: alice
    password: alice-password
    use_tls: true
```

!!! important
    The `username` and `password` must correspond to an existing user account on the
    server. A new persistent database has no accounts unless you created one during
    installation; see
    [Creating the first account](../server-usage/user-accounts.md#creating-the-first-account).
    When the server runs on an in-memory database, it creates `admin` with password
    `admin` by default.

## `terminal` section

| Setting   | Description | If omitted |
|-----------|-------------|------------|
| `color`   | `auto` colors the output on a terminal, unless [`NO_COLOR`](../getting-started/environment-variables.md#terminal-output) is set. `always` also colors it in a file or a pipe. `never` turns color off. | `auto` |
| `symbols` | What borders, bullets and spinners are drawn with: `unicode`, `ascii`, or `auto` for Unicode if the terminal can show it. Names and other text are shown as they are. | `auto` |

## `logging` section

See [Logging](../server-usage/logging.md).

## `aliases` section

| Setting  | Description                                                    | If omitted |
|----------|----------------------------------------------------------------|------------|
| `local`  | Aliases that are expanded only as the first word of a command. | `{}`       |
| `global` | Aliases that are expanded anywhere in a command.               | `{}`       |

See [Alias configuration](aliases-and-resource-files.md#alias-configuration) for how these
work together with the aliases set at the prompt.

## Connecting over TLS

When the server is set up for [HTTPS](../server-usage/server-configuration.md#https), set
`use_tls` to `true`, or pass `--tls`. The client does not detect HTTPS and never falls back
to HTTP, so the setting must match the server.

For a private certificate authority, point `tls_ca_file` at the CA certificate bundle.
For a self-signed certificate, use a copy of the server's public certificate.

```yaml title="data/client/client_config.yaml"
servers:
  production:
    remote_host: 10.0.0.5
    remote_port: 9999
    username: alice
    password: alice-password
    use_tls: true
    tls_ca_file: data/client/server.pem
```

```shell
uv run consortium.py client --host 10.0.0.5 --username alice --password --tls --tls-ca-file data/client/server.pem
```

The certificate must name the address in `remote_host`. A certificate that does not, or that
is not trusted, is refused with a `RestAPITLSError` that gives the reason. So is a
`tls_ca_file` set without `use_tls`, before anything is sent.

!!! warning
    Without `use_tls`, the client sends the username and password unencrypted, even to a
    server that only accepts HTTPS.

## Custom configuration and command line overrides

To load a client configuration file from a different location, use the
`-c`/`--client-config` flag when starting the client.

```shell
uv run consortium.py client -c path/to/custom_client_config.yaml
```

Every setting except the aliases can also be overridden from the command line without editing
the file (see [Client Usage Overview](client-usage-overview.md#configuration-overrides)).
Relative paths in the file are resolved against the project root, and those passed to a flag
against your current working directory. See
[Configuration precedence](../server-usage/server-configuration.md#configuration-precedence)
for which value wins.
