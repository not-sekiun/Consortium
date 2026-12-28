# Managing Roles

`consortium role` manages the server's roles in the configured database: the roles that
user accounts hold and that grant their permissions (see
[Roles and Permissions](../server-usage/roles-and-permissions.md)).

```shell
uv run consortium.py role list
uv run consortium.py role show OPERATOR --json
```

`role` finds the database the same way [`account`](managing-accounts.md#which-database-is-used)
does, and like it refuses an in-memory database. Unlike `account`, `role` has no
interactive browser; running it without a subcommand prints its help.

## Identifying roles

Commands take a role's name or its ID. An unknown role lists the available ones and exits
with code `2`.

## Listing and inspecting

```shell
uv run consortium.py role list [--json]
uv run consortium.py role show <role> [--json]
```

## Creating and changing roles

```shell
uv run consortium.py role create <name> [--description <text>] [--permission <permission> ...] [--dry-run] [--json]
uv run consortium.py role update <role> [--name <name>] [--description <text>] [--permission <permission> ... | --clear-permissions] [--dry-run] [--json]
```

Repeat `--permission` for each permission the role grants. On `update`, `--permission`
replaces all of the role's permissions, `--clear-permissions` removes them all, and leaving
both out keeps them. An `update` must change at least one field. An unknown permission
lists every valid one, and the
[permission catalog](../server-usage/roles-and-permissions.md#permission-catalog) describes
them.

`--permission` also takes `ALL`, or a
[permission group](../server-usage/roles-and-permissions.md#permission-groups) such as
`listeners`, `read` or `listeners:read`. Add `--dry-run` to see the permissions a group
stands for without saving the role.

```shell
uv run consortium.py role create AUDITOR --description "Reads agents." --permission READ_ALL_AGENTS --permission READ_ALL_AGENT_TASKS
uv run consortium.py role create LISTENER_ADMIN --permission listeners --permission agents:read
uv run consortium.py role update AUDITOR --name AUDIT
```

Role names must be unique and cannot be empty or only whitespace.

## Deleting roles

```shell
uv run consortium.py role delete <role> [--yes] [--dry-run] [--json]
```

`delete` asks for confirmation first, defaulting to **No**. Pass `--yes` to skip the prompt;
without a terminal, `--yes` or `--dry-run` is required.

A role cannot be deleted while user accounts hold it. The error names those accounts; move
them to another role with `account update <account> --role <role>` first.

## Running servers

Role changes are saved to the database immediately, but a running server keeps the role
permissions it loaded at startup until it restarts. To change roles on a running server
without a restart, use the client's `role` command or the REST API instead (see
[Managing roles](../server-usage/roles-and-permissions.md#managing-roles)).
