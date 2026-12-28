# CLI Usage Overview

`consortium` is the single command line entry point for running Consortium and
managing its local state.

Run it from the project root in either of two equivalent ways:

```shell
uv run consortium.py <command> [options]
uv run python -m consortium <command> [options]
```

Running `consortium` with no command prints the command list with examples.

## Commands

| Command     | Purpose                                                                                                                 | Guide                                                       |
|-------------|-------------------------------------------------------------------------------------------------------------------------|-------------------------------------------------------------|
| `server`    | Start the Consortium server.                                                                                            | [Server Usage](../server-usage/server-usage-overview.md)    |
| `client`    | Start the interactive client.                                                                                           | [Client Usage](../client-usage/client-usage-overview.md)    |
| `harness`   | Start the interactive agentic harness UI, or run a single prompt with `--prompt`.                                       | [Harness Usage](../harness-usage/harness-usage-overview.md) |
| `extension` | Scaffold extensions. Install, enable, disable, inspect and uninstall extensions or bundles. Clear the data they stored. | [Managing Extensions](managing-extensions.md)               |
| `repo`      | Inspect, export and delete entries in the `assets`, `artifacts` and `payloads` repositories.                            | [Managing Repositories](managing-repositories.md)           |
| `account`   | Create, update, inspect and delete server user accounts stored in the database.                                         | [Managing Accounts](managing-accounts.md)                   |
| `role`      | Create, update, inspect and delete server roles stored in the database.                                                 | [Managing Roles](managing-roles.md)                         |

`server`, `client`, and `harness` have their own flags and configuration files (see their
guides above). The rest of this page covers the management commands: `extension`, `repo`,
`account`, and `role`.

## Interactive browsers and direct commands

`extension`, `repo`, and `account` work in two modes, while `role` is direct-commands-only
(running `consortium role` with no subcommand prints its help and exits with a usage
error; see [Managing Roles](managing-roles.md)):

- **Interactive browser (`extension`, `repo`, `account`).** Running the command on its own
  (`consortium extension`) or with `browse` (`consortium extension browse`) opens a
  full-screen browser for that domain. `consortium extension browse --type <type>` opens
  the extension browser filtered to one type (`plugin`, `event-hook`, `listener`, `agent`,
  or `agent-handler`), and `consortium repo browse <repository>` opens the repository browser directly
  on `assets`, `artifacts`, or `payloads`. After an action in the browser succeeds, the
  browser prints the equivalent direct command so you can reuse it in scripts. Passwords
  are never included in it.
- **Direct commands.** A complete subcommand (`consortium extension list`,
  `consortium role list`) runs once and exits, which suits scripts and automation. An
  incomplete one exits with a usage error; it never falls back to interactive prompts.
  `extension create`, `extension install` and `account create` accept `--interactive` to
  prompt for their inputs instead.

The browsers and `--interactive` need a terminal. Without one they exit with a usage error
that points to the direct commands.

All browsers share the same keys:

| Key                  | Action                        |
|----------------------|-------------------------------|
| `Up` / `Down`    | Move                          |
| `Enter`            | Open details                  |
| `Space`            | Select (for multi-item actions) |
| `/`            | Search                        |
| `Tab`              | Change filter                 |
| `a`                | Open the actions menu         |
| `r`                | Refresh                       |
| `Esc`              | Back                          |
| `Ctrl+C`           | Cancel and exit               |

The browsers re-read manifests, repositories and accounts every time they show details,
refresh or finish an action, so changes made elsewhere appear without restarting.

## Common options

Direct commands accept these options where they apply:

| Option      | Effect                                                                                                                                        |
|-------------|-----------------------------------------------------------------------------------------------------------------------------------------------|
| `--json`    | Print a JSON envelope on stdout instead of tables: `{"ok": true, "result": ..., "errors": []}`.                                               |
| `--dry-run` | Show what would change without changing anything.                                                                                             |
| `--yes`     | Skip confirmation prompts for destructive actions. It never selects targets you did not name, installs invalid manifests or overwrites files. |
| `--verbose` | Print diagnostic logs to stderr, such as the server services' log lines for the operation. Not available on `browse`, whose full-screen display stderr output would corrupt. |

Stdout carries only a command's primary output: its tables, summaries or JSON envelope.
Errors, warnings and `--verbose` diagnostics go to stderr, so `--json` output can always be
parsed.

## Exit codes

| Code  | Meaning                                                                                                                                    |
|-------|--------------------------------------------------------------------------------------------------------------------------------------------|
| `0`   | Success, including no-ops such as enabling an already enabled extension.                                                                   |
| `1`   | The operation failed, or some items in a batch failed.                                                                                     |
| `2`   | Usage error: a missing or ambiguous target, a confirmation needed without a terminal, or an interactive command run without a terminal. |
| `130` | Cancelled with `Ctrl+C`.                                                                                                                 |

## Working alongside a running server

The management commands work on local files and the configured database directly. They do
not go through a running server:

- `repo` changes do not update an already running server's in-memory repository index
  until the server restarts.
- `account` changes are saved to the database immediately, but sessions already active on
  a running server are not revoked. See [Managing Accounts](managing-accounts.md).
- `role` changes are saved to the database immediately, but a running server keeps the role
  permissions it loaded at startup until it restarts. See [Managing Roles](managing-roles.md).
- `extension` changes take effect when the server restarts. Until then it keeps its extensions
  loaded, so they can store data again after it is cleared. See
  [Clearing stored data](managing-extensions.md#clearing-stored-data).

See [Session revocation](../server-usage/user-accounts.md#session-revocation) to compare
the effect of each change through the CLI, interactive client and REST API.
