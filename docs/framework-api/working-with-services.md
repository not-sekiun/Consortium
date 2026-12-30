# Working with Services

Every extension interacts with the server through `self.services`. The
[Services Reference](../reference/services/services-overview.md) documents each service on
its own; this page maps what you want to do to the service that does it, with links to
the matching [tutorial](tutorials/tutorials-overview.md) or guide.

All services listed below are on `self.services` for every extension unless marked as
available only to a specific extension kind.

## Agents, tasks and interactive streams

| I want to... | Service | Guide or tutorial |
|---|---|---|
| List, inspect, rename, task or remove any agent, or cancel one of its tasks | [`agents`](../reference/services/agents-service-reference.md) | [Survey every new agent](tutorials/survey-every-new-agent.md), [Build a live status page](tutorials/build-a-live-status-page.md) |
| Read task snapshots, fetch event log entries, or delete finished tasks | [`tasks`](../reference/services/tasks-service-reference.md) | [Survey every new agent](tutorials/survey-every-new-agent.md), [Build a live status page](tutorials/build-a-live-status-page.md) |
| Open, inspect or dispose streaming channels for live I/O | [`channels`](../reference/services/channels-service-reference.md) | [Capability Channels](agents/building-an-agent-profile/capability-channels.md) |
| Register, check in, and exchange task messages with agents on my listener *(listeners only)* | [`connected_agents`](../reference/services/connected-agents-service-reference.md) | [Task Message Muxing](listeners/building-a-listener-profile/task-message-muxing.md) |

## Listeners, payloads and staging

| I want to... | Service | Guide or tutorial |
|---|---|---|
| Look up a listener template by label, ID or type | [`listener_templates`](../reference/services/listener-templates-service-reference.md) | [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |
| Create, configure, start, stop or delete listeners | [`listeners`](../reference/services/listeners-service-reference.md) | [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |
| Look up an agent template by label, ID or compatible listener type | [`agent_templates`](../reference/services/agent-templates-service-reference.md) | [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |
| Create, configure, start, stop or delete agent generators | [`agent_generators`](../reference/services/agent-generators-service-reference.md) | [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |
| List, inspect, create, update or delete built payloads | [`payloads`](../reference/services/payloads-service-reference.md) | [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |
| Reserve payload IDs and store payloads attributed to my template *(agent generators and build steps only)* | [`agent_templates_payloads`](../reference/services/agent-templates-payloads-service-reference.md) | [AgentGenerator](agents/building-an-agent-profile/agent-generator.md) |
| Create, update, delete or serve hosted stages backed by payloads or assets | [`staging`](../reference/services/staging-service-reference.md) | [Staging](agents/staging.md), [Set up an operation in one step](tutorials/set-up-an-operation-in-one-step.md) |

## Files and harvested credentials

| I want to... | Service | Guide or tutorial |
|---|---|---|
| Upload, list, update or delete operator assets | [`assets`](../reference/services/assets-service-reference.md) | [Collect files and credentials](tutorials/collect-files-and-credentials.md) |
| Store, list, update or delete agent artifacts | [`artifacts`](../reference/services/artifacts-service-reference.md) | [Collect files and credentials](tutorials/collect-files-and-credentials.md) |
| Read assets and save artifacts attributed to the current agent *(agent capabilities only)* | [`agent_file_manager`](../reference/services/agent-file-manager-service-reference.md) | [Collect files and credentials](tutorials/collect-files-and-credentials.md) |
| Store, deduplicate, search or reveal harvested credentials and their sightings | [`credentials`](../reference/services/credentials-service-reference.md) | [Collect files and credentials](tutorials/collect-files-and-credentials.md) |

## Events, HTTP endpoints and persistent data

| I want to... | Service | Guide or tutorial |
|---|---|---|
| Subscribe to framework events dynamically or trigger events | [`events`](../reference/services/events-service-reference.md) | [Build a live status page](tutorials/build-a-live-status-page.md), [Event Types](event-hooks/event-types.md) |
| Register FastAPI routes, mount ASGI apps, enforce Consortium auth or call the server API internally | [`extension_app`](../reference/services/extension-app-service-reference.md) | [Plugin HTTP Endpoints](plugins/building-a-plugin/plugin-http-endpoints.md), [Build a live status page](tutorials/build-a-live-status-page.md) |
| Store JSON collections scoped to my extension that survive restarts | [`extension_database`](../reference/services/extension-database-service-reference.md) | [Persisting Extension Data](persisting-extension-data.md), [Survey every new agent](tutorials/survey-every-new-agent.md) |

## Users, accounts and permissions

| I want to... | Service | Notes |
|---|---|---|
| Create, update, delete, list or authenticate persistent user accounts | [`user_accounts`](../reference/services/user-accounts-service-reference.md) | All methods are `async`. Passwords are stored as Argon2id hashes; updating an account updates active sessions immediately without revoking them. |
| List active user sessions, update display names, create sessions or revoke sessions | [`users`](../reference/services/users-service-reference.md) | Synchronous in-memory registry. Use `delete_all_by_user_account_id()` to kick every active session for an account. |
| Manage RBAC roles and check whether a role grants a permission | [`authorization`](../reference/services/authorization-service-reference.md) | Role CRUD methods are `async`. `has_permission(role_id, permission)` is synchronous and never hits the database. For HTTP routes, prefer `self.services.extension_app.auth.requires(...)`. |

## Inspecting loaded extensions

| I want to... | Service | Notes |
|---|---|---|
| Look up loaded plugins by label or ID, or start, stop, restart and cancel them | [`plugins`](../reference/services/plugins-service-reference.md) | Lookups (`get`, `get_by_label`, `get_all`) are synchronous; lifecycle controls (`start`, `stop`, `restart`, `cancel`) are `async`. |
| Inspect loaded event hooks by ID or filter | [`event_hooks`](../reference/services/event-hooks-service-reference.md) | Read-only, synchronous (`get`, `get_all`). |
| Inspect loaded agent handlers or look up the handler that owns an agent type | [`agent_handlers`](../reference/services/agent-handlers-service-reference.md) | Read-only, synchronous (`get_all`, `get_by_agent_type`). |

## Server environment and logging

| I want to... | Service | Notes |
|---|---|---|
| Read the active server configuration (host, port, timeouts, limits) | [`server_config`](../reference/services/server-config-service-reference.md) | Read-only via `self.services.server_config.current`. |
| Locate server directories and files (data, logs, extensions, repositories) | [`paths`](../reference/services/paths-service-reference.md) | Exposes `pathlib.Path` attributes such as `server_data_directory`, `server_logs_directory` and `extensions_directory`. |
| Read the running Consortium version and release metadata | [`release`](../reference/services/release-service-reference.md) | Cached read-only model via `self.services.release.current`. |
| Add, update or remove server log sinks, or gate secrets behind `log_secrets` | [`logging`](../reference/services/logging-service-reference.md) | Use `self.logger` for normal extension logs; use `self.services.logging` to manage server-wide sinks or wrap session diagnostics with `secret()`. |

## Good to know before calling services

- **Sync vs. async:** In-memory registries and lookups (such as `agents.get_all()`,
  `listeners.create()`, `staging.create()`, `assets.get_all()`, `events.register_handler()`)
  are synchronous. Database-backed operations (`tasks`, `credentials`, `user_accounts`,
  `extension_database`, repository writes) and runnable lifecycle controls (`start()`,
  `stop()`, `cancel()`) are `async`. Check the service's reference page if you are unsure.
- **Snapshots vs. live objects:** `Task`, `Credential`, `UserAccount` and `Role` are
  immutable snapshots. To see changes made after you fetched one, read it again from its
  service.
- **Exceptions:** Service calls raise subclasses of `BaseServiceError`, `BaseObjectError`
  or `BaseFrameworkError`, all carrying a stable `.code` string. See
  [Exceptions](../reference/services/services-overview.md#exceptions).
