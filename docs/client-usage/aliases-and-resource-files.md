# Aliases and Resource Files

The client provides two facilities for cutting down on repetitive typing: **aliases**
for
shortening individual commands, and **resource files** for replaying a whole sequence of
commands. Both are available in every interpreter through the core `alias` and `rc`
commands.

## Aliases

The `alias` command creates named shortcuts for commands. Aliases set with it are saved in
`data/client/aliases.json`, so they survive across client restarts. Aliases that should
always be there belong in the [client configuration file](#alias-configuration).

| Sub command                       | Description                    |
|-----------------------------------|--------------------------------|
| `alias list`                      | List the active aliases and the file each one comes from |
| `alias set <name> "<command>"`    | Set an alias                   |
| `alias set -g <name> "<command>"` | Set a global alias             |
| `alias unset <name>`              | Remove an alias set with `alias set` |
| `alias load`                      | Read the client configuration and the saved aliases again |
| `alias load <path>`               | Replace the active aliases with those in a file |

```text
alias list
alias set ll "session list"
alias set -g admin_login "session connect -u admin -p admin -rh 127.0.0.1 -rp 9999"
alias unset ll
```

<div data-asciinema-cast="demos/aliases_demo.cast"></div>

There are two kinds of alias:

- A **local alias** (without `-g`) only expands when it is the first token of a line. It
  behaves like a command shortcut and will not expand elsewhere.
- A **global alias** (`-g`) expands as a token anywhere in the line, which is useful for
  abbreviating frequently typed arguments.

The terms local and global describe where an alias can expand in a command, not which
interpreter can use it. Both kinds are available in every interpreter. For example, a
local alias only replaces the command name at the beginning of the line:

```text
alias set ll "session list"
ll                     # Expands to: session list
help ll                # Does not expand ll
```

A global alias can replace a matching token at the beginning, middle, or end of the
line:

```text
alias set -g server "-rh 127.0.0.1 -rp 9999"
session connect -u admin -p admin server
# Expands to: session connect -u admin -p admin -rh 127.0.0.1 -rp 9999
```

Aliases are not expanded in the arguments of the `alias` command itself, so you can always
replace or unset one by its name.

If you set an alias whose name already exists, the client asks before overwriting it. Pass
`--yes` to `alias set` to overwrite it without being asked.

### Alias configuration

Aliases come from two files:

- The [client configuration file](client-configuration.md), `data/client/client_config.yaml`
  or the one passed with `-c`, for the aliases you always want. You edit it, and the client
  never changes it.
- `data/client/aliases.json` for the ones set at the prompt. The client writes it, and
  creates it the first time you use `alias set`.

The shipped configuration has two aliases. `local` and `global` hold the two kinds, and each
entry maps an alias name to the command text that replaces it. Quote names that are symbols:

```yaml title="data/client/client_config.yaml"
aliases:
  local:
    "?": help
    "!": exec
  global: {}
```

When both files have an alias of the same name, the one set at the prompt is used. `alias
unset` removes it, which brings the configured one back. To remove a configured alias, edit
the configuration file.

After you edit either file, run `alias load` or restart the client. If one of them cannot be
read, `alias load` keeps the active aliases as they are.

`alias load <path>` replaces the active aliases with those in another file until you load
again or restart, and saves nothing. The file has the same format as `aliases.json`, in which
both objects are required:

```json title="data/client/aliases.json"
{
  "local_aliases": {
    "ll": "session list"
  },
  "global_aliases": {}
}
```

## Resource files

The `rc` command runs a batch of commands from a file in the current interpreter. This
is
useful for scripting a standard setup, such as bringing up a listener and a generator in
one step.

```text
rc setup.txt
```

A resource file contains one command per line. Blank lines and lines beginning with `#`
are
treated as comments and ignored:

```text title="setup.txt"
# Stand up a listener
listeners
use a1b2c3d4-...
set port 8443
create
listeners

# Produce an agent
generators
use e5f6a7b8-...
set callback_port 8443
create
```

<div data-asciinema-cast="demos/resource_files_demo.cast"></div>

Commands run from a resource file execute in the current interpreter context, and their
prompt is prefixed with `[RC]` so you can tell replayed commands apart from ones you
type
interactively.

### Commands that wait for you

A resource file cannot answer a question: the line after a command that asks one is run as the
next command. A command that asks for confirmation therefore pauses the file until you answer
it at the prompt. To run a file unattended, write the commands like this:

| Command | In a resource file |
|---|---|
| `delete` for an agent or a listener | Asks if the agent is active or the listener has connected agents. Pass `--yes` to skip the question |
| `alias set` | Asks if the alias exists. Pass `--yes` to skip the question |
| `task watch` | Asks if `--limit` is over 100. Runs until the task finishes or you press `Ctrl-C` |
| `task attach`, `channel attach` | Runs until the channels close or you detach |
| `set`, `set <option>` | Needs a value. Without one it prints an error, and the file continues |
| `reset --all` | Runs without asking |
