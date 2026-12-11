# Managing Accounts

`consortium account` manages the server's user accounts in the configured database: the same
accounts clients log in with over the REST API and Events WebSockets API.

```shell
uv run consortium.py account                   # interactive browser
uv run consortium.py account list --json       # direct command
```

## Which database is used

`account` finds the database the same way `consortium server` does: from
`data/server/server_config.json`, or the file passed with `-s`/`--server-config`, with
`CONSORTIUM_DATABASE_URL` taking precedence over both. See
[Server Configuration](../server-usage/server-configuration.md).

Unlike the server, `account` never falls back to a temporary in-memory database. If the
configured database cannot be reached or uses an incompatible pre-hashing schema, the
command fails instead of appearing to succeed against a database that is thrown away when
it exits.

A new database has no user accounts. Create the first one with `account create` (see
[User Accounts](../server-usage/user-accounts.md#creating-the-first-account)).

## Identifying accounts

Commands take an account's username, its UUID, or an unambiguous UUID prefix of at least 4
characters. An ambiguous prefix lists the matches and exits with code `2`.

## Listing and inspecting

```shell
uv run consortium.py account list [--role <role>] [--json]
uv run consortium.py account show <account> [--permissions] [--json]
```

`--permissions` adds the permissions the account's role grants. Password hashes are never
shown or included in JSON output.

## Creating and changing accounts

```shell
uv run consortium.py account create <username> --role <role> [--password [<password>]] [--dry-run] [--json]
uv run consortium.py account create --interactive
uv run consortium.py account update <account> [--username <name>] [--role <role>] [--password [<password>]] [--dry-run] [--json]
uv run consortium.py account passwd <account> [--password [<password>]] [--json]
```

`create` requires `--role` (or picks one interactively with `--interactive`). `--role`
takes a role's name or ID, and the role must exist in the database (see
[Managing Roles](managing-roles.md)); a missing or unknown role lists the available ones.

### Supplying passwords

`--password` takes the password in one of two ways:

| Form                   | Use                                                                                                    |
|------------------------|--------------------------------------------------------------------------------------------------------|
| `--password`           | Reads the first line of standard input, or in a terminal prompts for it twice without echoing it. Recommended. |
| `--password <value>`   | Takes the password as an argument.                                                                     |

`create` and `passwd` prompt in a terminal even without `--password`. `update` only changes
the password when `--password` is given. Passwords must be non-empty printable ASCII and
at most 1024 characters long.

!!! warning
    `--password <value>` exposes the password through shell history and process listings,
    where other users of the machine may see it. Prefer a bare `--password`.

```shell
printf '%s\n' "$NEW_PASSWORD" | uv run consortium.py account passwd alice --password
```

Because the value is optional, put a bare `--password` after any positional arguments:
`account create --password alice` takes `alice` as the password.

Without a terminal, a command that needs a password and has no `--password` exits with a usage
error. The interactive browser never prints passwords, including in the equivalent direct
commands it shows after an action.

## Deleting accounts

```shell
uv run consortium.py account delete <account> [<account> ...] [--yes] [--dry-run] [--json]
```

`delete` asks for confirmation first, defaulting to **No**. Pass `--yes` to skip the prompt;
without a terminal, `--yes` or `--dry-run` is required.

`account` does not stop you from deleting or demoting your administrators. When a delete
leaves no accounts at all, nobody can log in to the server, so `delete` warns and the JSON
result reports `no_accounts_remain`. Create a new account with `account create`.

## Running servers and sessions

Account changes are saved to the database immediately, but sessions already active on a
running server are not revoked. A deleted account, or one whose password or role changed,
keeps any session it already has until that session expires or the server restarts. Use the
REST API to revoke sessions immediately.
