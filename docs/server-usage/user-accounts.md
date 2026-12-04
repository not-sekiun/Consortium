# User Accounts

User accounts are persisted in the configured SQL database, PostgreSQL by default. Set
the connection URL in `data/server/server_config.json` or override it with
`CONSORTIUM_DATABASE_URL` (see [Server Configuration](server-configuration.md)). Accounts
hold the credentials and roles used to connect over the REST API and Events WebSockets API.

At startup, `data/server/user_accounts.json` is used only as the initial seed file when
the `user_accounts` table does not yet exist. Editing this file after the table exists,
even if the table is empty, does not update the database. Account mutations through the
API update the database and do not write back to `user_accounts.json`.

!!! warning
    It is **highly recommended** to change the default user accounts before deploying the
    server to prevent unauthorized access.

These are the default user accounts in the seed file.

```json title="user_accounts.json"
[
    {
        "username": "admin",
        "password": "admin",
        "role": "ADMIN"
    },
    {
        "username": "operator",
        "password": "operator",
        "role": "OPERATOR"
    },
    {
        "username": "spectator",
        "password": "spectator",
        "role": "SPECTATOR"
    }
]
```

| Field      | Description                                           | Restrictions                                                                                                                                                                            |
|------------|-------------------------------------------------------|-----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `username` | The username of the user.                             | - Cannot contain leading or trailing whitespace characters.<br>- Cannot be an empty string.<br>- Can only contain printable ASCII characters.<br>- Must be unique across user accounts. |
| `password` | The password of the user.                             | - Cannot be an empty string.<br>- Can only contain printable ASCII characters.                                                                                                          |
| `role`     | The role controlling the user's access to the server. | - Must correspond to a role defined in [`role_permissions.json`](roles-and-permissions.md).                                                                                             |

The `role` field determines the permissions a user has when connecting to the server. The
three roles shipped by default provide the following broad levels of access:

| Role        | Permissions                                                                                                   |
|-------------|---------------------------------------------------------------------------------------------------------------|
| `ADMIN`     | Can perform all actions on the server.                                                                        |
| `OPERATOR`  | Can perform most actions on the server except actions that **involve managing other user accounts or users**. |
| `SPECTATOR` | Can only perform actions that **read** information from the server.                                           |

The exact permissions granted by each role, and how to customize roles or define your own,
are covered in [Roles and Permissions](roles-and-permissions.md).

## Session revocation

Deleting a user account through the API immediately revokes all of its active sessions.
Changing its role does the same, including promotions and the requesting session if it
belongs to that account. This also applies when the update changes both role and password.
After a role change, the user must log in again to continue.

Changing a password without changing the role revokes all other active sessions for that
account while keeping the requesting session active. If the request changes another
account's password, all sessions for that account are revoked.

Username-only updates and updates that leave the account's values unchanged leave
existing sessions active. Revoked access tokens are rejected with `401`.

Existing events WebSocket connections detect revocation on their next send or receive
and close with code `1008`. See
[Session and permission revocation](../server-api/events-websockets-api/authentication.md#session-and-permission-revocation)
for the connection lifecycle.
