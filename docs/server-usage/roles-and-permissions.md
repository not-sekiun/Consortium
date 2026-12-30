# Roles and Permissions

Access to the server is governed by **roles**. Every user account is assigned a role (see
[User Accounts](user-accounts.md)), and each role grants a set of fine grained
**permissions**, where every permission authorizes a single action against the server's
REST API, Events WebSocket API, or Channels WebSocket API.

Roles are stored in the server's SQL database alongside the user accounts. Each role has:

| Field         | Description                                                                         |
|---------------|-------------------------------------------------------------------------------------|
| `role_id`     | A UUID that identifies the role. It never changes, even when the role is renamed.   |
| `name`        | A unique name such as `ADMIN`, not empty or only whitespace. Roles can be renamed. |
| `description` | What the role is for.                                                               |
| `permissions` | The permissions the role grants, from the [permission catalog](#permission-catalog). |

A user account refers to its role by `role_id`, so renaming a role keeps every account that
holds it. API responses show an account's role as `{role_id, name, description}`.

## Default roles

When the server creates a new database it adds three roles:

| Role        | Access                                                                                                     |
|-------------|------------------------------------------------------------------------------------------------------------|
| `ADMIN`     | Every permission, through [`ALL`](#all-permissions), including managing user accounts and roles.           |
| `OPERATOR`  | Runs operations (listeners, agents, tasks and repositories), but cannot manage user accounts, users or roles. |
| `SPECTATOR` | Read-only access to operations.                                                                            |

These roles are added only when the database is first created. After that they are ordinary
roles: you can rename them, change their permissions or delete them, and the server never
adds them back.

!!! note
    A permission added in a later release of Consortium is not added to existing roles,
    except those that grant [`ALL`](#all-permissions). Grant it to the other roles that need
    it after upgrading.

## Managing roles

Roles can be managed from three places:

| Where                                                                       | Requires                                      | When changes apply to a running server |
|-----------------------------------------------------------------------------|-----------------------------------------------|----------------------------------------|
| The client's `role` command                                                 | The role permissions below (`ADMIN` has them) | Immediately                            |
| The REST API at `/api/roles`                                                 | The role permissions below (`ADMIN` has them) | Immediately                            |
| The [`consortium role`](../cli-usage/managing-roles.md) command on the server host | Access to the database                     | When the server restarts               |

In the client:

```plaintext
role list
role info OPERATOR
role create AUDITOR -d "Reads agents" -p READ_ALL_AGENTS -p READ_ALL_LISTENERS
role create LISTENER_ADMIN -p listeners -p agents:read
role update AUDITOR -n AUDIT -p READ_ALL_AGENTS
role delete AUDIT
```

Roles are given by name or ID. `--permission` on an update replaces all of the role's
permissions. Changing a role's permissions through the client or the REST API applies to
every session holding the role from its next request, without logging anyone out.
Assigning a different role to an account ends that account's sessions through the
client or REST API. See [Session revocation](user-accounts.md#session-revocation)
for a comparison with local CLI changes.

A role cannot be deleted while user accounts hold it. Move those accounts to another role
first. Users logged in without an account whose role is deleted lose every permission.

!!! note
    Renaming a role does not update the role name shown for sessions that were already
    logged in; it is corrected when they log in again. Their permissions are not affected.

## Permission groups

The client's `role` command and `consortium role` accept a group anywhere they accept a
permission:

| Group                   | Grants                                          | Example          |
|-------------------------|-------------------------------------------------|------------------|
| A domain                | Every permission of one part of the server      | `listeners`      |
| An action               | Every permission for that action, in any domain | `read`           |
| A domain and an action  | The permissions that are in both                | `listeners:read` |

The action is the first word of a permission's name, in lowercase: `read`, `create`,
`update`, `delete`, `start`, `stop`, `cancel`, `task`, `upload`, `download`, `reveal`,
`logout` or `use`. The domains are:

| Domain             | Permissions                                                                 |
|--------------------|-----------------------------------------------------------------------------|
| `user-accounts`    | User accounts, including logging one out                                    |
| `roles`            | Roles                                                                       |
| `users`            | Users, including logging one out                                            |
| `server`           | The server's release and configuration                                      |
| `listeners`        | Listeners and listener templates                                            |
| `agent-generators` | Agent generators and agent templates                                        |
| `remote-providers` | Remote providers                                                            |
| `agents`           | Agents and their tasks                                                      |
| `events`           | `USE_EVENTS_WEBSOCKET`                                                      |
| `channels`         | `USE_CHANNELS_WEBSOCKET`                                                    |
| `assets`           | Assets                                                                      |
| `artifacts`        | Artifacts                                                                   |
| `payloads`         | Payloads                                                                    |
| `credentials`      | Harvested credentials                                                       |
| `stages`           | Stages                                                                      |
| `encryption`       | The events of encryption keys and profiles                                  |

A group is shorthand for typing its permissions. The role stores the permissions, not the
group, so a permission added to the group in a later release is not added to the role. The
REST API accepts only the names in the [permission catalog](#permission-catalog).

!!! warning
    `update`, `roles` and `user-accounts` let their holder become an administrator, by
    adding permissions to their own role or by moving their account to another role. The
    server does not limit them to permissions they already have.

`read` differs from the default `SPECTATOR` role: it includes reading user accounts and
roles, but not `USE_EVENTS_WEBSOCKET` or `UPDATE_OWN_USER`.

## Permission catalog

The permissions below are the complete set the server recognizes. They are grouped by the
REST API endpoint or WebSocket API they authorize.

### All permissions

| Permission | Grants                                                             |
|------------|--------------------------------------------------------------------|
| `ALL`      | Every permission below, and those that later releases add.         |

### User account and session management

| Permission                | Grants                                          |
|---------------------------|-------------------------------------------------|
| `LOGOUT_USER_ACCOUNT`     | Log out a user account by its user account ID.  |
| `LOGOUT_USER`             | Log out a user by its user ID.                  |
| `CREATE_USER_ACCOUNT`     | Create a new user account.                      |
| `READ_USER_ACCOUNT`       | Read a user account by its user account ID.     |
| `READ_ALL_USER_ACCOUNTS`  | Read all user accounts.                         |
| `READ_OWN_USER_ACCOUNT`   | Read the caller's own user account.             |
| `UPDATE_OWN_USER_ACCOUNT` | Update the caller's own user account.           |
| `UPDATE_USER_ACCOUNT`     | Update any user account by its user account ID. |
| `DELETE_USER_ACCOUNT`     | Delete a user account by its user account ID.   |

### Roles

| Permission       | Grants                        |
|------------------|-------------------------------|
| `CREATE_ROLE`    | Create a new role.            |
| `READ_ALL_ROLES` | Read all roles.               |
| `READ_ROLE`      | Read a role by its role ID.   |
| `UPDATE_ROLE`    | Update a role by its role ID. |
| `DELETE_ROLE`    | Delete a role by its role ID. |

### Users

| Permission        | Grants                        |
|-------------------|-------------------------------|
| `READ_OWN_USER`   | Read the caller's own user.   |
| `READ_ALL_USERS`  | Read all connected users.     |
| `READ_USER`       | Read a user by its user ID.   |
| `UPDATE_OWN_USER` | Update the caller's own user. |
| `UPDATE_USER`     | Update a user by its user ID. |

### Server

| Permission            | Grants                             |
|-----------------------|------------------------------------|
| `READ_SERVER_RELEASE` | Read the server's release version. |
| `READ_SERVER_CONFIG`  | Read the server's configuration.   |

### Listeners

| Permission                    | Grants                                      |
|-------------------------------|---------------------------------------------|
| `CREATE_LISTENER`             | Create a listener from a listener template. |
| `READ_ALL_LISTENER_TEMPLATES` | Read all listener templates.                |
| `READ_LISTENER_TEMPLATE`      | Read a listener template by its ID.         |
| `READ_ALL_LISTENERS`          | Read all listeners.                         |
| `READ_LISTENER`               | Read a listener by its listener ID.         |
| `START_LISTENER`              | Start a listener by its listener ID.        |
| `STOP_LISTENER`               | Stop a listener by its listener ID.         |
| `CANCEL_LISTENER`             | Cancel a listener by its listener ID.       |
| `UPDATE_LISTENER`             | Update a listener by its listener ID.       |
| `DELETE_LISTENER`             | Delete a listener by its listener ID.       |

### Agent generators and agents

| Permission                  | Grants                                               |
|-----------------------------|------------------------------------------------------|
| `CREATE_AGENT_GENERATOR`    | Create an agent generator from an agent template.    |
| `READ_ALL_AGENT_TEMPLATES`  | Read all agent templates.                            |
| `READ_AGENT_TEMPLATE`       | Read an agent template by its ID.                    |
| `READ_ALL_AGENT_GENERATORS` | Read all agent generators.                           |
| `READ_AGENT_GENERATOR`      | Read an agent generator by its ID.                   |
| `START_AGENT_GENERATOR`     | Start an agent generator by its ID.                  |
| `STOP_AGENT_GENERATOR`      | Stop an agent generator by its ID.                   |
| `CANCEL_AGENT_GENERATOR`    | Cancel an agent generator by its ID.                 |
| `UPDATE_AGENT_GENERATOR`    | Update an agent generator by its ID.                 |
| `DELETE_AGENT_GENERATOR`    | Delete an agent generator by its ID.                 |
| `READ_ALL_REMOTE_PROVIDERS` | Read all connected remote providers.                 |
| `READ_REMOTE_PROVIDER`      | Read a connected remote provider by its provider ID. |
| `READ_ALL_AGENTS`           | Read all agents.                                     |
| `READ_AGENT`                | Read an agent by its agent ID.                       |
| `READ_ALL_TASKS`            | Read all agent tasks.                                |
| `READ_TASK`                 | Read an agent task by its task ID.                   |
| `TASK_AGENT`                | Task an agent by its agent ID.                       |
| `UPDATE_AGENT`              | Update an agent by its agent ID.                     |
| `DELETE_AGENT`              | Delete an agent by its agent ID.                     |
| `CANCEL_TASK`               | Cancel an agent task by its task ID.                 |
| `DELETE_TASK`               | Delete an agent task by its task ID.                 |

`READ_ALL_TASKS` also permits filtering the task list by agent. Reading one
task uses `READ_TASK`, including when that task belongs to a
particular agent; there are no separate permissions for these agent filters.

### Events WebSocket API

| Permission             | Grants                                       |
|------------------------|----------------------------------------------|
| `USE_EVENTS_WEBSOCKET` | Connect to and use the Events WebSocket API. |

Subscribing to an event also requires the permission to read the object it is about:

| Events                                                                                           | Permission               |
|--------------------------------------------------------------------------------------------------|--------------------------|
| `SERVER_*`                                                                                       | None                     |
| `LISTENER_*`                                                                                     | `READ_LISTENER`          |
| `AGENT_GENERATOR_*`                                                                              | `READ_AGENT_GENERATOR`   |
| `AGENT_REGISTERED`, `AGENT_CHECKED_IN`, `AGENT_UPDATED`, `AGENT_DEREGISTERED` and `AGENT_DELETED` | `READ_AGENT`             |
| `AGENT_TASKED` and `TASK_*`                                                                      | `READ_TASK`              |
| `CHANNEL_*`                                                                                      | `USE_CHANNELS_WEBSOCKET` |
| `USER_*`                                                                                         | `READ_USER` (see below)  |
| `PAYLOAD_*`                                                                                      | `READ_PAYLOAD`           |
| `ASSET_*`                                                                                        | `READ_ASSET`             |
| `ARTIFACT_*`                                                                                     | `READ_ARTIFACT`          |
| `CREDENTIAL_*` and `CREDENTIALS_BULK_INGESTED`                                                   | `READ_CREDENTIAL`        |
| `STAGE_*`                                                                                        | `READ_STAGE`             |
| `ENCRYPTION_KEY_*`                                                                               | `READ_ENCRYPTION_KEY`    |
| `ENCRYPTION_PROFILE_*`                                                                           | `READ_ENCRYPTION_PROFILE` |

Everyone can subscribe to `USER_UPDATED`, which a session receives when its own display
name, username, role or permissions change. Receiving it for other sessions requires
`READ_USER`.

By default, `SPECTATOR` can subscribe to every event except `CHANNEL_*`.

Users without `USE_EVENTS_WEBSOCKET` can still log in with the interactive client, but it
does not announce new agents, task results or finished listeners and agent generators. If a
role loses the permission while its users are connected, their client sessions continue
without live updates. If it gains the permission, they have to reconnect to get them.

### Channels WebSocket API

| Permission               | Grants                                                         |
|--------------------------|----------------------------------------------------------------|
| `USE_CHANNELS_WEBSOCKET` | List open channels and attach to any of them over a WebSocket. |

`ADMIN` and `OPERATOR` include `USE_CHANNELS_WEBSOCKET` by default; `SPECTATOR` does not.

### Assets

| Permission        | Grants                           |
|-------------------|----------------------------------|
| `UPLOAD_ASSET`    | Upload assets to the server.     |
| `DOWNLOAD_ASSET`  | Download assets from the server. |
| `READ_ALL_ASSETS` | Read all assets.                 |
| `READ_ASSET`      | Read an asset by its asset ID.   |
| `UPDATE_ASSET`    | Update an asset by its asset ID. |
| `DELETE_ASSET`    | Delete an asset by its asset ID. |

### Artifacts

| Permission           | Grants                                 |
|----------------------|----------------------------------------|
| `DOWNLOAD_ARTIFACT`  | Download artifacts from the server.    |
| `READ_ALL_ARTIFACTS` | Read all artifacts.                    |
| `READ_ARTIFACT`      | Read an artifact by its artifact ID.   |
| `UPDATE_ARTIFACT`    | Update an artifact by its artifact ID. |
| `DELETE_ARTIFACT`    | Delete an artifact by its artifact ID. |

### Payloads

| Permission          | Grants                              |
|---------------------|-------------------------------------|
| `DOWNLOAD_PAYLOAD`  | Download payloads from the server.  |
| `READ_ALL_PAYLOADS` | Read all payloads.                  |
| `READ_PAYLOAD`      | Read a payload by its payload ID.   |
| `UPDATE_PAYLOAD`    | Update a payload by its payload ID. |
| `DELETE_PAYLOAD`    | Delete a payload by its payload ID. |

### Credentials

| Permission                 | Grants                                                               |
|----------------------------|----------------------------------------------------------------------|
| `CREATE_CREDENTIAL`        | Store credentials, one at a time or in bulk.                         |
| `READ_ALL_CREDENTIALS`     | List credentials without their secrets.                              |
| `READ_CREDENTIAL`          | Read a credential and its sightings by its ID, without its secret.   |
| `REVEAL_CREDENTIAL_SECRET` | Read a credential's plaintext secret, its hash and its length.       |
| `UPDATE_CREDENTIAL`        | Update a credential's status, description, tags or data.             |
| `DELETE_CREDENTIAL`        | Delete a credential and its sightings.                               |

The `read` group does not include `REVEAL_CREDENTIAL_SECRET`. `ADMIN` and `OPERATOR`
include it by default; `SPECTATOR` does not. Filtering the credential list by secret hash
requires it as well, because the filter shows whether a guessed secret is right.

`CREATE_CREDENTIAL` can show the same: storing a credential reports whether an identical
one, with the same realm, username and secret, was already stored.

### Stages

| Permission        | Grants                                 |
|-------------------|----------------------------------------|
| `CREATE_STAGE`    | Create a hosted stage.                 |
| `READ_ALL_STAGES` | Read all hosted stages.                |
| `READ_STAGE`      | Read a hosted stage by its stage ID.   |
| `UPDATE_STAGE`    | Update a hosted stage by its stage ID. |
| `DELETE_STAGE`    | Delete a hosted stage by its stage ID. |

`ADMIN` and `OPERATOR` include all stage permissions by default; `SPECTATOR` includes
`READ_ALL_STAGES` and `READ_STAGE`.

### Encryption

| Permission                | Grants                                                                         |
|---------------------------|--------------------------------------------------------------------------------|
| `READ_ENCRYPTION_KEY`     | Receive the events of encryption keys and certificates, without their secrets. |
| `READ_ENCRYPTION_PROFILE` | Receive the events of encryption profiles.                                     |

Encryption keys and profiles are managed by extensions and have no REST API. All default
roles include both permissions.
