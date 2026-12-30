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
progress with ASCII characters. The [`symbols` setting](client-configuration.md#terminal-section)
changes what it draws with. If its output goes to a file or a pipe with an encoding that
lacks a character, that character is written out, for example as `\u4f60`.

At startup the client logs in to the first server in its configuration file, or to the one
named with `--server`. If that succeeds, it opens in the **Home** interpreter. If it fails,
the client starts in **disconnected mode** instead (see
[Managing Client Sessions](client-sessions/managing-client-sessions.md)).

## Configuration file

The client reads its configuration from `data/client/client_config.yaml`:

| Section    | Purpose                                                          | Reference                                                        |
|------------|------------------------------------------------------------------|------------------------------------------------------------------|
| `servers`  | The servers the client can log in to, with their credentials and TLS settings. | [Client Configuration](client-configuration.md#servers-section) |
| `terminal` | Color, and the symbols that the output is drawn with.            | [Client Configuration](client-configuration.md#terminal-section) |
| `logging`  | Log level, destination, rotation, and retention.                 | [Logging](../server-usage/logging.md)                            |
| `aliases`  | The aliases that are always there.                               | [Alias configuration](aliases-and-resource-files.md#alias-configuration) |

See [Configuration precedence](../server-usage/server-configuration.md#configuration-precedence)
for how flags, file settings and defaults interact.

## Command line options

| Flag                    | Description                                                                       |
|-------------------------|-----------------------------------------------------------------------------------|
| `-c`, `--client-config` | Path to a custom client configuration file.                                       |
| `--server <name>`       | Name of the server in the file to log in to at startup, instead of the first one. |

### Configuration overrides

Every setting in the configuration file, except the aliases, has a flag that replaces it for
this run. Relative paths are resolved against the current working directory. `none` stands for
`null` in the flags that accept it.

The flags for the details of a server replace those of the one the client logs in to at
startup, for that login only. If the file has no servers, they have to give all four required
settings.

| Flag                      | Setting               | Description                                                                          |
|---------------------------|-----------------------|--------------------------------------------------------------------------------------|
| `--host <host>`           | `remote_host` of the server | Server address to connect to.                                                  |
| `--port <port>`           | `remote_port` of the server | Server port to connect to.                                                     |
| `--username <username>`   | `username` of the server | Username to log in as.                                                            |
| `--password [<password>]` | `password` of the server | Password to log in with. With no value, reads the first line of standard input, or prompts in a terminal. |
| `--tls`, `--no-tls`       | `use_tls` of the server | Whether to [connect over HTTPS and WSS](client-configuration.md#connecting-over-tls). |
| `--tls-ca-file <path>`    | `tls_ca_file` of the server | PEM file of the certificates to trust, or `none` for the system's.             |
| `--color <when>`          | `terminal.color`      | `auto`, `always` or `never`.                                                         |
| `--symbols <set>`         | `terminal.symbols`    | `auto`, `unicode` or `ascii`.                                                        |

The flags for the `logging` section are listed in
[Logging](../server-usage/logging.md#command-line-flags).

```shell
uv run consortium.py client --server production
uv run consortium.py client --host 10.0.0.5 --username alice --password
```

!!! warning
    Passing `--password <value>` exposes the password through shell history and process
    listings. Prefer a bare `--password`.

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

<div data-asciinema-cast="demos/interpreters_demo.cast"></div>

## IDs

Lists show the first 8 characters of each ID. That is enough for any command that takes an
ID:

```text
info 0785ee10
asset delete 0785
```

- Type at least 4 characters. If more than one item has an ID that starts with them, the
  command asks for more and changes nothing.
- A command that takes several IDs looks up all the short ones before it changes anything.
- Looking up the start of an ID uses the list, so it needs the permission to list that kind
  of item. A whole ID does not.
- A command that takes a name or an ID, such as `role info`, tries the name first, so it
  always needs the permission to list.
- `task list` finds an agent that was deleted only by its whole ID, which `task list`
  without an ID shows above the tasks of that agent.

`Tab` completes whole IDs. To see them, add `-f` or `--full-id` to a list command, for
which the other columns make room.

## Searching and sorting lists

Most list commands take these options. They apply to the whole list, so `--limit` keeps
the first items in the order you asked for:

| Option          | Effect                                                              |
|-----------------|---------------------------------------------------------------------|
| `--search TEXT` | Only items with this text in one of the searched fields, ignoring case. |
| `--sort FIELD`  | Order by this field, ascending.                                     |
| `--reverse`     | The opposite order. On its own, it reverses the default order.      |
| `--limit N`     | At most this many items, up to 1000.                                |

```text
list --search dc01 --sort datetime_last_checked_in --reverse --limit 20
asset list --search beacon
task list --reverse --limit 10
```

`<command> list --help` names the fields that are searched and the fields to sort by.
`remote_provider list` has no `--sort` or `--reverse`, `channel list` has only `--limit`,
and `session list` has none of these, as the client holds its sessions itself.

`task list` without an agent shows one table for each agent. The order applies within each
table, and `--limit` to all of them together: `task list --reverse --limit 10` shows the 10
newest tasks, grouped by agent.

## Commands and help

Every command parses its own arguments internally and ships with a built-in help menu.
There is no need to memorize argument formats: use `help` at any time.

```text
help              # list every command available in the current interpreter, grouped by area
help <command>    # show a command's summary and usage
<command> --help  # show full argument help and any built-in examples
```

<div data-asciinema-cast="demos/help_demo.cast"></div>

The client provides tab completion for command names and for their arguments (session
IDs, listener IDs, template IDs, option names, and so on). Completions update live as
the
server emits events, so newly created resources become completable without a manual
refresh.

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

Connected interpreters also expose server, remote provider, user, account, role, and credential management commands
(subject to your role's permissions):

| Command        | Description                                                                        |
|----------------|------------------------------------------------------------------------------------|
| `server`       | Inspect server runtime configuration (`server config`) and release info (`server release`) |
| `remote_provider` | Inspect (`list`, `info`) connected [remote providers](../server-usage/server-configuration.md#remote-providers) |
| `user`         | Inspect (`list`, `info`), `rename`, or force `logout` currently logged-in users    |
| `user_account` | Manage user accounts (`list`, `info`, `create`, `update`, `delete`, `logout`)      |
| `role`         | Manage roles and their permissions (`list`, `info`, `create`, `update`, `delete`)  |
| `credential`   | Inspect (`list`, `info`, `sightings`), reveal (`secret`), `update`, or `delete` harvested credentials |

```text
server release
user list
user rename "Operator One"
user_account list
user_account create alice secretpass OPERATOR
user_account update -o oldpass -p newpass
role list
role info OPERATOR
credential list --realm CORP --status VALID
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

- [Client Configuration](client-configuration.md): the servers the client logs in to, TLS and
  how its output is drawn.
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
