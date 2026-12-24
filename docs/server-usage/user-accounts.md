# User Accounts

User accounts are persisted in the configured SQL database: persistent SQLite at
`data/server/consortium.db` by default (or PostgreSQL under Docker Compose). Set the
connection URL in `data/server/server_config.yaml` or override it with
`CONSORTIUM_DATABASE_URL` or `-db`/`--database` (see
[Server Configuration](server-configuration.md)). Accounts hold the credentials and roles
used to connect over the REST API and Events WebSocket API.

## Creating the first account

A new persistent database has no user accounts, so nobody can log in until you create one.
Every time the server starts against a persistent database with no accounts, it logs a
warning with the command to create one. Create the first administrator on the server host
with the [`consortium account`](../cli-usage/managing-accounts.md) command, which writes
to the same database the server uses:

```shell
uv run consortium.py account create admin --role ADMIN
```

With the Docker install, run it inside the server container:

```shell
docker compose exec server python /consortium/consortium.py account create admin --role ADMIN
```

The command prompts for the password. Once an administrator exists, you can also manage
accounts from the client with `user_account`:

```plaintext
user_account list
user_account info [user_account_id]
user_account create <username> <password> <role>
user_account update [user_account_id] [-u <username>] [-p <password>] [-o <old_password>] [-r <role>]
user_account delete <user_account_id>
user_account logout <user_account_id>
```

For example, `user_account create alice secretpass OPERATOR` creates an `OPERATOR` account
(roles are accepted by name or ID). When updating your own account without specifying a
`user_account_id`, `--old-password` (`-o`) is required alongside `--password` (`-p`), and
`--role` (`-r`) cannot be changed. Run `user_account <sub-command> --help` in the client
for full details.

!!! note
    An in-memory database (whether selected with `-db`/`--database` or entered by fallback;
    see [Server Configuration](server-configuration.md#database)) starts empty every time
    and cannot be reached by `consortium account`, so the server creates an `ADMIN` account
    in it at startup. The [in-memory account settings](server-usage-overview.md#in-memory-database-account)
    control its username and password. The database is discarded when the server stops.

## Account fields

| Field      | Description                                           | Restrictions                                                                                                                                                                            |
|------------|-------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `username` | The username of the user.                             | - Cannot contain leading or trailing whitespace characters.<br>- Cannot be an empty string.<br>- Can only contain printable ASCII characters.<br>- Must be unique across user accounts. |
| `password` | The password of the user.                             | - Cannot be an empty string.<br>- At most 1024 characters.<br>- Can only contain printable ASCII characters.                                                                            |
| `role`     | The role controlling the user's access to the server. | - Must be a role stored in the database. Commands accept the role's name or ID.                                                                                                        |

The `role` field determines the permissions a user has when connecting to the server. A new
database has three roles, `ADMIN`, `OPERATOR` and `SPECTATOR`. What each one grants, and
how to change roles or define your own, is covered in
[Roles and Permissions](roles-and-permissions.md).

## Password storage

Passwords are stored in the database as **Argon2id** hashes, never in plaintext. No REST
API endpoint or CLI command ever returns a user's password or password hash, and `422`
validation errors on password fields omit the rejected input value. If an existing hash was
created with weaker Argon2 parameters, the server transparently rehashes it on the next
successful login.

!!! important "Upgrading from a pre-hashing database"
    Databases created by an earlier version that stored a plaintext `password` column are
    rejected at startup with `IncompatibleDatabaseSchemaError`. Neither the server nor
    `consortium account` falls back to an in-memory database for this error. Point the
    server at a new database, or drop the `user_accounts` table and recreate accounts with
    `consortium account create`.

## Updating accounts

An update request can change several fields at once: username and password for your own
account, or any of username, password and role for another account. Updates are atomic.
Every supplied field is validated before anything is written, and the change is saved in a
single step, so an error response means nothing changed and a success response means every
field you sent was applied.

Changing your own password requires your current password. The server checks it at the
moment the update is applied, so two requests racing to change the same password cannot
both succeed with the old one.

If the connection drops before the response arrives, the update may or may not have been
applied. The client warns when this happens during a password change.

## Session revocation

Each login creates a separate session. The interactive client uses the REST API,
so both have the same effect on live sessions. The local
[account](../cli-usage/managing-accounts.md#running-servers-and-sessions) and
[role](../cli-usage/managing-roles.md#running-servers) commands write directly to
the database.

| Change | Interactive client or REST API | Local CLI |
|---|---|---|
| Rename an account or leave all values unchanged | All sessions stay active. | All sessions stay active. |
| Change your own password | Only the session that made the change stays active for that account. | All sessions stay active. |
| Reset another account's password | All sessions for that account end. | All sessions stay active. |
| Assign a different role, including a promotion | All sessions for that account end, even if the password changes in the same request. | Existing sessions keep their previous role. |
| Delete an account | All sessions for that account end. | Existing sessions stay active. |
| Edit a role's permissions | Sessions stay active. The new permissions apply at the next check. | The running server keeps its cached permissions until restart. |
| Rename a role | Sessions keep the old display name until the next login. Permissions stay the same. | Existing sessions keep the old name and permissions. |
| Delete a role | Sessions still using that role lose its permissions at the next check. | The running server keeps its cached permissions until restart. |

You can delete a role only after moving all accounts that hold it to other roles.
Sessions without an associated account can still hold the deleted role.

To revoke access immediately, use the interactive client or REST API. Logging out
a single user ends just that session. Logging out an account ends all its sessions.
Revoked tokens receive HTTP `401`. A session that remains active but lacks a required
permission receives HTTP `403` for that operation.

An events WebSocket closes with code `1008` on its next send or receive if the
session ends or its role loses `USE_EVENTS_WEBSOCKET`. An idle connection can
remain open until then. See
[Session and permission revocation](../server-api/events-websockets-api/authentication.md#session-and-permission-revocation)
for the connection lifecycle.
