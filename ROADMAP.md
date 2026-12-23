# Roadmap

This document tracks planned architectural improvements and longer-term capabilities for Consortium.

Items are grouped by the primary area they live in (API, Client, Server, Framework & Extensions, Repository Web UI, Harness). Each item carries a **Touches** line naming the package(s) a change has to reach, so cross-cutting work is easy to spot: the item sits under the area that owns it, and **Touches** lists everywhere else it lands.

---

## API

### API Clients Without Stored Credentials

**Status:** something to consider, not decided.

**Touches:** `consortium/api` (`RestAPI`, `WebsocketsEventsAPI`); `consortium/client` (`ClientSession`, `session info`, the banner, `user_account update`); `consortium/harness` (`ServerSession`).

#### Current State & Limitations

`RestAPI` takes the username and password in its constructor and keeps them as public, writable attributes. After login the token identifies the session, not the credentials, so the stored copies can be wrong:

* **Stale usernames:** An admin can rename an account while it is logged in. Its sessions stay valid and the server reports the new name, but `RestAPI.username`, and the terminal client's banner, toolbar, `session list` and `session info`, keep showing the old one. `session info` already fetches the current user from the server, but only uses the role from it.
* **Misleading attributes:** Changing `remote_host` or `remote_port` does not change where requests go, because the URL is built in the constructor. Changing `username` or `password` does nothing until the next `connect()`, and `password` has to be a `SecretStr` when set this way.
* **Duplicate copies:** `ClientSession` keeps its own username and password and writes changes into `RestAPI` through `update_credentials()`, although a terminal session never logs in twice.
* **Unverifiable password:** `session info -p` shows the password that was typed. The server stores only a hash, so it cannot be checked, and it is wrong if the connection drops after the server has saved a password change.

#### Goal

Have the API clients hold only what they need: a fixed server address and the current session token.

#### What It Will Take

1. **Credentials as Login Arguments**
   * Replace `connect()` and `disconnect()` on `RestAPI` with `login(username, password)` and `logout()`, and store neither credential. Leaving the `async with` block still logs out. This is a breaking change, and entering the block no longer logs in by itself.
2. **Read-Only State**
   * Make `remote_host` and `remote_port` read-only on both clients, and `logged_in` read-only on `RestAPI`.
3. **Terminal Client**
   * Show the server's username in `session info` and the banner. The toolbar and `session list` cannot wait on a request, so they show the last known name.
   * Remove `update_credentials()`, the stored password and `session info -p`.
4. **Harness**
   * Pass the configured credentials to `login()`, including when it logs in again after a `401`.

---

## Client

_No dedicated client-only items tracked yet. Operator-facing work currently lives under API, Harness and Repository Web UI._

---

## Server

### Hot-Reloading & Hot-Unloading for HTTP-Owning Extensions

**Touches:** `consortium/server` (`AppService`, the root FastAPI/uvicorn app, mount lifespans, path-ownership and auth middleware); bundled plugins that own HTTP surfaces (for example `consortium_mcp`).

#### Current State & Limitations

Extensions can contribute FastAPI routers (`extension_app_service.include_router`) and ASGI mounts (`extension_app_service.mount`) during startup. Each registration has a small app of its own, which `ExtensionDispatcher` calls for the requests under its path. Once startup completes, `AppService.freeze()` locks further HTTP mutations (`AppConfigurationFrozenError`), and each mount's lifespan is entered in a task of its own.

Because of this design, unloading or reloading any extension that owns HTTP routes or mounts is currently blocked with `ExtensionRequiresServerRestartError`:

* **Frozen registrations:** `AppService` accepts no registration after startup, and has no way to replace one while requests are being served.
* **Server-scoped ASGI lifespans:** Mounted ASGI app lifespans (for example, `consortium_mcp`'s `FastMCP` app) run in separate tasks, but are entered together when the server starts and only exit on full server shutdown.
* **Zombie HTTP surfaces & leaked resources:** Allowing an unload without detaching HTTP registrations would either leave endpoints permanently returning `503 Service Unavailable` (with stale `/openapi.json` entries and leaked references) or route traffic into a torn-down plugin after `on_teardown()` has run.
* **No re-registration after unload:** Even if an HTTP plugin were unloaded, reloading it or reusing its URL prefix would fail against the frozen `AppService`.
* **Workaround today:** HTTP-owning plugins can still be stopped, started, cancelled, and restarted (`stop_plugin_by_plugin_id` / `start_plugin_by_plugin_id`). While stopped, `ExtensionDispatcher` returns `503 Service Unavailable` for their paths.

#### Goal

Support live unloading, loading, and reloading of HTTP-owning extensions without restarting the Consortium server or dropping the listening socket.

#### What It Will Take

1. **Swappable Registrations**
   * `ExtensionDispatcher` already looks up the registration for each request, so what is left is letting `AppService` add, remove, or atomically swap registrations after startup.
2. **Per-Plugin Lifespan Management**
   * Each lifespan already runs in its own task. Enter it on plugin load and exit it on plugin unload, instead of with the server.
3. **In-Flight Request Draining**
   * Track active requests per plugin registration. On unload/reload, immediately reject new requests to that plugin's paths with `503`, wait for in-flight HTTP/SSE/WebSocket requests to drain (with a configurable timeout/force-cancel), and only then exit the plugin's lifespan and run `on_teardown()`.
4. **OpenAPI & Middleware Consistency**
   * Invalidate and rebuild the OpenAPI schema (`/openapi.json`, `/docs`) when plugin routes change, and ensure the lookup `ExtensionDispatcher` makes for each request (`get_registration_for_path`) reads from a consistent snapshot during swaps.
5. **Cross-Plugin Schema Consumers**
   * Handle plugins that snapshot the parent app's OpenAPI schema at startup (such as `consortium_mcp`, through `get_openapi_schema()`), either via a schema-change notification hook or coordinated re-sync/reload.
6. **Transactional Rollback on Reload Failure**
   * If a reloaded plugin fails `on_setup()`, route/namespace validation, or mount lifespan startup, roll back cleanly without leaving partial registrations or broken middleware state.

### Terminal Task Event-Log Immutability

**Touches:** `consortium/server` (`TasksDatabase`, `TaskExecution`, the tasks service); `consortium/framework` (`EventLogger` / `EventLogStore`).

**Depends on:** merging `refactor/task-execution`, which adds the `TasksDatabase` and `TaskExecution` described below. Neither is on `dev` yet.

#### Current State & Limitations

A task's event-log writes (`TasksDatabase.append_event_log_entry`, `update_progress`, `clear_progress`, reached through the capability's `EventLogger`) filter only on task ID, not on task state. A capability that violates its contract — suppressing its `CancelledError` and continuing to run past the stop grace period, or leaving a background task running after it returns — can therefore still append entries or overwrite progress on a task whose terminal outcome has already been saved and announced, corrupting the durable history of a finished task.

`TaskExecution` already cancels the capability, waits the grace period, logs a loud warning, and redacts/ignores any late exception, so this only bites a misbehaving extension; it is a low-severity audit-integrity gap, not a crash. (Found in the Astra 6.3 pre-merge review of `refactor/task-execution`, December 2026.)

#### Goal

Guarantee that once a task is terminal, nothing can mutate its event log or progress.

#### What It Will Take (one of)

1. **Persistence-boundary guard:** have the three event-log write methods refuse writes to a task not in a pending state, which needs a new infrastructure error type and its mapping through the event-log store and service layers (see `docs/agents/layers-and-errors.md`).
2. **Logger detachment:** have `TaskExecution` neuter the capability's `EventLogger` when it abandons the capability. Lighter, but does not cover writes from a background task the capability spawned after a normal completion.

---

## Framework & Extensions

### Extension Label Length Limit

**Status:** deferred, not decided. Discussed on 18 December 2026 and deferred again on 24 December 2026.

**Touches:** `consortium/framework` (`is_valid_extension_label`, the extension metadata validation); `consortium/server` (the `extension_store_entries` table, `ExtensionStoreService`).

#### Current State & Limitations

The framework puts no limit on the length of an extension's label, but the extension store accepts at most 255 characters. The store uses the label as its `namespace`, the first column of the primary key `(namespace, collection, key)`, and all three columns share one limit, `EXTENSION_STORE_IDENTIFIER_MAX_LENGTH`.

* **Backwards dependency:** A label the framework accepts can be rejected because of a database column's width, which labels should know nothing about. An extension with a 256-character label fails to load, even if it never stores anything.
* **Index size on Postgres:** Postgres limits a whole index entry to about 2,700 bytes. Three 255-character values can need up to 3,060 bytes, because collection names and keys may hold non-ASCII text, so values that pass the store's own check can still fail to save. SQLite has neither limit.

The impact is low: the longest bundled label is 39 characters, and a label that is too long is reported as a load error for that extension alone.

#### Goal

Have the framework own the rule for labels and the database follow it, so that every valid label can be stored.

#### Options

1. **Limit labels in the framework (preferred so far):** Have `is_valid_extension_label` reject labels over 128 characters, and size the `namespace` column from that limit. Labels are ASCII, so the current 255-character limits on collections and keys then always fit in a Postgres index entry.
2. **Store a hash of the label:** Labels stay unlimited, but the table can no longer be read by hand and namespaces cannot be listed by label.
3. **Keep labels in a table of their own:** Entries refer to a label by ID. This keeps labels readable, but adds a table and a lookup.

#### Decide at the Same Time

* Whether to keep `delete_namespace` and `list_namespaces` on `ExtensionStoreService`. Only tests call them today, but an administrator could use `delete_namespace` to remove an extension's stored data.

### Stable Server Contract for Extensions

**Status:** deferred, not decided. Discussed on 24 December 2026. Worth doing once third-party extensions have to survive server changes, or the framework ships as a separate SDK. Until then, bundled extensions can be updated in the same commit as the server.

**Touches:** `consortium/framework` (a package for the contract, `ExtensionServicesMixin`, the base classes); `consortium/server` (`ExtensionServices` and its per-object versions, the services, their exceptions); `consortium/extensions`.

#### Current State & Limitations

`self.services` gives extensions the server's own service objects, typed with the server's own classes. Nothing says which parts are safe to rely on, so any server refactor can break an extension.

* **Extensions import the server:** Bundled extensions import errors, models, helpers and service types from `consortium.server`.
* **The framework imports the server:** The base classes import `LoggerType` and the MITRE ATT&CK objects when they load, a few functions import server errors and services when they run, and type hints name `Agent`, `Task` and the services types. The framework cannot be installed without the server.
* **Large surface:** Extensions can reach 27 services with about 180 public methods, which document about 87 server error classes between them. The bundled extensions use 16 of those services.

#### Goal

Have the framework define what extensions can rely on, as typed protocols and base error classes that the server implements, so that neither extensions nor the framework import `consortium.server`.

#### What It Will Take

1. **Clear the Simple Imports** (useful without the rest)
   * Give the framework base classes for the four errors extensions catch today (`ResourceNotFoundError`, `AgentNotFoundError`, `AgentTaskNotFoundError`, `AgentTypeResolutionError`). The server's errors inherit from them and keep their constructors, messages and codes.
   * Move `atomic_write_bytes` and `ReleaseFileModel` into the framework.
   * Add an architecture test that stops extensions importing `consortium.server`, with a list of the remaining exceptions that can only shrink.
2. **Move the Contract One Service at a Time**
   * Move a service's protocol and the errors it documents together, starting with the ones extensions use most: the extension app service, payloads, assets, artifacts and connected agents.
   * Add accounts, roles, logging sinks and the rest only when an extension needs them. They stay reachable, without the promise.
3. **Free the Framework From the Server**
   * Move `LoggerType` and the MITRE ATT&CK objects out of the server, and replace the remaining server types in the framework with protocols.

#### Constraints

* Keep `self.services` as the only way to reach the server. The branch `prototype/extension-server-api` adds a second one, `self.server`, with a wrapper around each service. Use it as a reference for the method descriptions and the import test, not as a base.
* This is about stability, not security. Extensions are fully trusted.

_Cross-cutting items that reach `consortium/framework` are listed under their owning area and name it in **Touches** (for example, Terminal Task Event-Log Immutability)._

---

## Repository Web UI

### Streaming Media Previews and Downloads

**Touches:** `consortium/extensions/plugins/repository_webui` (the web UI and its browser JS); `consortium/server` (the repository content endpoint and its auth); `consortium/api`.

#### Current State & Limitations

The Repository Web UI authenticates every API call with a bearer token in the `Authorization` header. Requests the browser makes on its own (`<video>`/`<audio>`/`<img>` sources, PDF iframes, navigating to a download link) cannot carry that header, so the page fetches the whole file with `fetch()` into a `Blob` and plays or saves it from an object URL:

* **No progressive playback:** A large video downloads in full before playback starts and seeking is only possible after that.
* **Browser memory:** The whole file is held in memory for previews and for downloads (single files and batch ZIPs) before the save dialog appears.
* **Workaround today:** Image, PDF, audio and video previews over 50 MB ask before fetching, thumbnails are skipped above that size, and the Hex view reads any file in small pages.

The content endpoint already answers HTTP range requests (`206 Partial Content`), so the server side of streaming is in place; only authentication blocks it.

#### Goal

Let the browser stream media and downloads directly from the content endpoint, with immediate playback, seeking and downloads written straight to disk.

#### What It Will Take

1. **Browser-Native Authentication for Content Requests** (pick one)
   * **Short-lived signed URLs:** A route that issues a URL scoped to one resource (and subpath) and valid for about a minute. Smallest change; the URL can appear in logs and history while it is valid.
   * **Session cookie for the web UI:** An `HttpOnly`, `SameSite=Strict` cookie the plugin sets at login and checks alongside the bearer token, with CSRF protection for state-changing routes.
2. **Use Direct URLs in the UI**
   * Point media elements, PDF iframes, thumbnails and downloads at the authenticated URL instead of a `Blob`, then drop the 50 MB preview prompt.
3. **Revocation**
   * Signed URLs and cookies must stop working when the operator's session ends or their account is deleted or downgraded, consistent with the authorization model.

---

## Harness

### Agentic Harness Next Milestones

**Touches:** `consortium/harness` (`Engine`, the `prompt_toolkit` UI, permissions, audit log, `harness_config.yaml`).

#### Current State & Limitations

The agentic harness (`consortium harness`) supports multi-server Consortium tool execution (listeners, agent generators, agents and event-driven tasking, repository metadata and workspace transfers), confined workspace file tools, foreground and background shell jobs (`/jobs`), YAML permission rules with OPSEC safety level and MITRE ATT&CK filtering, interactive tool review, JSONL audit logging, history summarization, and a persistent inline `prompt_toolkit` UI.

Several gaps remain before the harness is comfortable for extended day-to-day operations:

* **No system prompt:** `Engine` constructs the LangGraph agent without a `system_prompt`, leaving the model with no built-in guidance on Consortium workflows, multi-server conventions, OPSEC discipline, background jobs, or workspace boundaries.
* **Opaque turn execution:** `Engine.arun()` blocks on `ainvoke()` while the UI shows only a generic `Thinking…` spinner. Safe tool calls execute silently without surfacing progress or failures until the turn completes, and assistant replies are not streamed incrementally.
* **No MCP client integration:** Permission rules already anticipate `mcp_*` tool patterns, but the harness cannot yet configure or load external MCP servers.
* **In-memory-only conversation state:** Conversation history lives only in memory (`InMemorySaver` and `Engine._history`) and is lost on exit, with no way to resume sessions, manually compact context, or view token usage.
* **No ambient server event feed:** `wait_for_task` connects to the events WebSocket on demand, but connected servers do not maintain a background subscription to surface new agent check-ins, listener/generator state changes, or completed async tasks automatically.
* **Limited provider and inspection ergonomics:** Only `ollama`, `openai`, and `anthropic` providers are supported, the active model cannot be switched at runtime, and there are no built-in slash commands to inspect loaded tools, test permission rules, or review audit entries.

#### Goal

Turn the harness from an early prototype into a transparent, extensible, session-capable operator interface for Consortium.

#### What It Will Take

1. **System Prompt & Operator Instructions**
   * Add a built-in Consortium operator system prompt covering multi-server usage, OPSEC/tasking conventions, background jobs, and workspace/transfer rules.
   * Support optional user-configured custom instructions or prompt files in `harness_config.yaml`.
2. **Live Tool-Call Visibility & Response Streaming**
   * Stream LangGraph execution events from `Engine` so the UI displays active tool calls, tool outcomes/errors, and incremental assistant output instead of a static `Thinking…` spinner.
3. **MCP Server Integration**
   * Add `mcp_servers` configuration to `harness_config.yaml` (stdio and Streamable HTTP transports) and route discovered MCP tools through the existing permission, review, and audit-log pipeline (`mcp_*`).
4. **Persistent Sessions & Context Controls**
   * Persist named sessions on disk so operators can list and resume conversations across runs (`/sessions`, `/resume`).
   * Add manual context compaction (`/compact`) and display estimated context/token usage in the status bar.
5. **Live Consortium Event Notifications**
   * Maintain a lightweight background WebSocket event subscription per connected server to notify the UI (and optionally inform agent context) of agent check-ins, task completions, and listener/generator lifecycle changes.
6. **Provider & UX Ergonomics**
   * Expand LLM backend support (for example Google Gemini and OpenAI-compatible endpoints) and add runtime `/model` switching.
   * Add inspection slash commands such as `/tools`, `/audit`, and permission rule dry-runs (`/rules`).
