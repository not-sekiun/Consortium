# Client Usage Overview

The Consortium client is an interactive REPL (read, evaluate, print loop) that operators
use to drive a running Consortium server. It authenticates against the server's REST
API,
subscribes to the Events WebSocket API for live updates, and exposes the server's
services through a set of short, self documenting commands.

The client is built with `prompt_toolkit` for the REPL and input handling, `aiohttp` for
the REST API calls, the `websockets` client for the Events WebSocket API, and `rich` for rendering
tables, panels, and other UI elements.

## Launching the client

Start the client from the project root after the server is already running:

```shell
uv run consortium.py client
```

!!! note
    On a Docker install the client runs in a container of its own, started with
    `docker compose run --rm client`. The commands are identical, but file transfers,
    `exec`, and loopback addresses behave differently. See
    [Running the Client in Docker](running-the-client-in-docker.md).

On a terminal that cannot show Unicode, the client draws its logo, tables, bullets and
progress with ASCII characters. The [`symbols` setting](#launching-the-client) changes what
it draws with. If its output goes to a file or a pipe with an encoding that
lacks a character, that character is written out, for example as `\u4f60`.

At startup the client reads `data/client/client_config.yaml` and logs in to the first server
in it, or to the one named with `--server`. The client never writes to this file; restart it
to apply changes. The shipped file contains the following settings. The installer may have
replaced the credentials when it created your account.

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

The client validates the selected file before applying
[command line overrides](../server-usage/server-configuration.md#configuration-precedence).
Every server in the file must have its four required settings, even if you pass them on the
command line. An unknown setting is an error. Quote text that YAML would read as something
else: a password of only digits has to be written `"123456"`.

`servers` holds any number of servers, each under a name you choose. Start a name with an
ASCII letter or digit. The remaining characters can be ASCII letters, digits, `_`, `.` or
`-`. The [harness](../harness-usage/configuration.md#servers-section-optional) has a list of
its own in the same format.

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

The client logs in to one server at startup and does not try the next one if that fails.
Without any servers it starts in disconnected mode.

| Setting of a server | Description                                                                 | If omitted |
|---------------|------------------------------------------------------------------------------------|---------------|
| `username`    | Account username. | Required |
| `password`    | Account password. | Required |
| `remote_host` | Server hostname or IP address. | Required |
| `remote_port` | Server port as an integer. | Required |
| `use_tls`     | Whether to connect over HTTPS and WSS. See [Connecting over TLS](#connecting-over-tls). | `false`  |
| `tls_ca_file` | Path to a PEM file of the certificates to trust in place of the system's. Relative paths are resolved against the project root. | `null` |

| `terminal` setting | Description | If omitted |
|---------------|------------------------------------------------------------------------------------|---------------|
| `color`       | `auto` colors the output on a terminal, unless [`NO_COLOR`](../getting-started/environment-variables.md#terminal-output) is set. `always` also colors it in a file or a pipe. `never` turns color off. | `auto` |
| `symbols`     | What borders, bullets and spinners are drawn with: `unicode`, `ascii`, or `auto` for Unicode if the terminal can show it. Names and other text are shown as they are. | `auto` |

See [Logging](../server-usage/logging.md) for the `logging` section and
[Alias configuration](aliases-and-resource-files.md#alias-configuration) for `aliases`.

!!! important
    The `username` and `password` must correspond to an existing user account on the
    server. A new persistent database has no accounts unless you created one during
    installation; see
    [Creating the first account](../server-usage/user-accounts.md#creating-the-first-account).
    When the server runs on an in-memory database, it creates `admin` with password
    `admin` by default.

Every setting except the aliases can be overridden on the command line without editing the
file. The flags for the details of a server replace those of the one the client logs in to at
startup, for that login only. If the file has no servers, they have to give all four required
settings. Relative paths are resolved against the current working directory:

| Flag                      | Description                                                                                                    |
|---------------------------|----------------------------------------------------------------------------------------------------------------|
| `-c`, `--client-config`   | Path to a custom client configuration file.                                                                    |
| `--server <name>`         | Name of the server in the file to log in to at startup, instead of the first one.                              |
| `--username <username>`   | Username to log in as (overrides `username`).                                                                  |
| `--password [<password>]` | Password to log in with (overrides `password`). With no value, reads standard input or prompts in a terminal.  |
| `--host <host>`           | Server address to connect to (overrides `remote_host`).                                                        |
| `--port <port>`           | Server port to connect to (overrides `remote_port`).                                                           |
| `--tls`, `--no-tls`       | Whether to connect over HTTPS and WSS (overrides `use_tls`).                                                   |
| `--tls-ca-file <path>`    | PEM file of the certificates to trust (overrides `tls_ca_file`), or `none` for the system's.                   |
| `--color <when>`         | `auto`, `always` or `never` (overrides `color`).                                                               |
| `--symbols <set>`        | `auto`, `unicode` or `ascii` (overrides `symbols`).                                                            |
| `-d`, `--debug` and `--log-*` | See [Logging](../server-usage/logging.md#command-line-flags).                                              |

```shell
uv run consortium.py client -c path/to/custom_client_config.yaml
uv run consortium.py client --server production
uv run consortium.py client --host 10.0.0.5 --username alice --password
```

!!! warning
    Passing `--password <value>` exposes the password through shell history and process
    listings. Prefer a bare `--password` (which prompts without echoing in a terminal, or
    reads the first line of standard input when piped).

The shipped [`logging` section](../server-usage/logging.md) writes client logs
to `data/client/logs/`. At `DEBUG` the client logs one line per
REST request with its method, URL, status, response length and duration, never the request
or response body. Passwords are not logged unless `log_traceback_variables` is on; see
[Passwords and secrets in logs](../server-usage/logging.md#passwords-and-secrets-in-logs).

If the initial connection succeeds the client opens in the **Home** interpreter. If it
fails, the client starts in **disconnected mode** instead (see
[Managing Client Sessions](client-sessions/managing-client-sessions.md)).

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

## Interpreters and context

The client is organized around **interpreters**. An interpreter is a mode that scopes
the
prompt to a particular kind of work and loads only the commands relevant to it.
Switching
interpreters is how you move between managing sessions, listeners, generators, and
agents.

| Interpreter           | Prompt                            | Purpose                                                     |
|-----------------------|-----------------------------------|-------------------------------------------------------------|
| Home                  | `Consortium (Home)`               | Manage client sessions across one or more servers           |
| Disconnected          | `Consortium`                      | A limited mode entered when no session is connected         |
| Listeners             | `Consortium (Listeners)`          | List, start, stop, and manage listeners                     |
| Use Listener Template | `Consortium (Listeners: <name>)`  | Configure a listener template and create a listener from it |
| Generators            | `Consortium (Generators)`         | Manage agent generators                                     |
| Use Agent Template    | `Consortium (Generators: <name>)` | Configure an agent template and create a generator from it  |
| Agents                | `Consortium (Agents)`             | List agents and inspect their tasks                         |
| Interact Agent        | `Consortium (Agents: <name>)`     | Task a single agent through its capabilities                |

The current interpreter is always reflected in the prompt, colored by area (listeners in
blue, generators in green, agents in red), so you can tell your context at a glance.

## Moving between interpreters

From any connected interpreter, a set of core navigation commands switch context:

| Command      | Switches to            |
|--------------|------------------------|
| `home`       | Home interpreter       |
| `listeners`  | Listeners interpreter  |
| `generators` | Generators interpreter |
| `agents`     | Agents interpreter     |

The `use` and `interact` commands enter the more specific "use template" and "interact
agent" interpreters, and running them for a resource drops you into its context. Running
`listeners`, `generators`, or `agents` again returns you to the parent interpreter.

A typical operator session flows like this:

```text
home                      # inspect and pick a client session
listeners                 # move into the listeners interpreter
  use <listener_template> # configure a template and create a listener
generators                # move into the generators interpreter
  use <agent_template>    # configure a template and create a generator
agents                    # once an agent checks in
  interact <agent_id>     # task the agent
```

## Commands and help

Every command parses its own arguments internally and ships with a built-in help menu.
There is no need to memorize argument formats: use `help` at any time.

```text
help              # list every command available in the current interpreter, grouped by area
help <command>    # show a command's summary and usage
<command> --help  # show full argument help and any built-in examples
```

![Client help demo](../assets/help_demo.gif)

The client provides tab completion for command names and for their arguments (session
IDs, listener IDs, template IDs, option names, and so on). Completions update live as
the
server emits events, so newly created resources become completable without a manual
refresh.

Lists show the first 8 characters of each ID. Commands need the whole ID: type its start
and press `Tab`, or add `-f` or `--full-id` to a list command to show whole IDs, for
which the other columns make room:

```text
list --full-id
asset list -f
```

Press `Ctrl+C` to stop the command that is running and return to the prompt. The client
stays connected. A request that already reached the server is not undone.

Other core commands available across interpreters:

| Command          | Description                                                  |
|------------------|--------------------------------------------------------------|
| `session`        | Manage client sessions from any interpreter                  |
| `clear`          | Clear the terminal screen                                    |
| `banner`         | Reprint the startup banner                                   |
| `alias`          | Create and manage command aliases                            |
| `rc <file>`      | Run commands from a resource file in the current interpreter |
| `exec <command>` | Execute a command in the system shell                        |
| `exit`           | Exit the current interpreter or the client                   |

Connected interpreters also expose server, remote provider, user, account, and role management commands
(subject to your role's permissions):

| Command        | Description                                                                        |
|----------------|------------------------------------------------------------------------------------|
| `server`       | Inspect server runtime configuration (`server config`) and release info (`server release`) |
| `remote_provider` | Inspect (`list`, `info`) connected [remote providers](../server-usage/server-configuration.md#remote-providers) |
| `user`         | Inspect (`list`, `info`), `rename`, or force `logout` currently logged-in users    |
| `user_account` | Manage user accounts (`list`, `info`, `create`, `update`, `delete`, `logout`)      |
| `role`         | Manage roles and their permissions (`list`, `info`, `create`, `update`, `delete`)  |

```text
server release
user list
user rename "Operator One"
user_account list
user_account create alice secretpass OPERATOR
user_account update -o oldpass -p newpass
role list
role info OPERATOR
```

Use `<command> --help` or `<command> <sub-command> --help` for full syntax and examples.
See [User Accounts](../server-usage/user-accounts.md) and
[Roles and Permissions](../server-usage/roles-and-permissions.md) for account and role
management details, and [Aliases and Resource Files](aliases-and-resource-files.md) for
automating repeated command sequences.

## Resource management commands

Assets, artifacts, and payloads are **repository resources**: they belong to the server
rather than to any one interpreter. Each is managed through a single command whose
operations are sub-commands. **Stages** make a payload or an asset available for listeners
to deliver, and are managed in the same way. All four commands are available in every
connected interpreter, listed together under the **Resource Management Commands** group in
`help`.

| Command    | Description                                                      |
|------------|------------------------------------------------------------------|
| `asset`    | List, inspect, upload, download, rename, describe, delete assets |
| `artifact` | List, inspect, download, rename, describe, delete artifacts      |
| `payload`  | List, inspect, download, rename, describe, delete payloads       |
| `stage`    | List, inspect, create, upload, update, delete stages             |

```text
asset list                   # run a sub-command
asset --help                 # list a command's sub-commands
asset upload --help          # show one sub-command's arguments and examples
```

Sub-command names, resource IDs and stage IDs tab complete, and the completions stay
current as the server emits resource and stage events. See
[Managing Assets](resource-management/managing-assets.md),
[Managing Artifacts](resource-management/managing-artifacts.md),
[Managing Payloads](resource-management/managing-payloads.md), and
[Managing Stages](resource-management/managing-stages.md).

## Where to go next

- [Running the Client in Docker](running-the-client-in-docker.md): the differences that
  apply when the client runs in a container.
- [Managing Client Sessions](client-sessions/managing-client-sessions.md): connect to
  servers and juggle multiple sessions.
- [Setting Up Listeners](listeners/setting-up-listeners.md) and
  [Using Listener Templates](listeners/using-listener-templates.md): stand up the
  network components agents connect through.
- [Setting Up Agent Generators](agent-generators/setting-up-agent-generators.md) and
  [Using Agent Templates](agent-generators/using-agent-templates.md): produce agents.
- [Tasking Agents](agents/tasking-agents.md): drive agents once they check in.
- [Managing Assets](resource-management/managing-assets.md),
  [Managing Artifacts](resource-management/managing-artifacts.md), and
  [Managing Payloads](resource-management/managing-payloads.md): work with the files
  that move between the client, the server, and your targets.
- [Managing Stages](resource-management/managing-stages.md): host a payload or an asset for
  listeners to deliver.
