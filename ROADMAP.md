# Roadmap

This document tracks planned architectural improvements and longer-term capabilities for Consortium.

Items are grouped by the primary area they live in (API, Client, Server, Framework & Extensions, Repository Web UI, Harness). Each item carries a **Touches** line naming the package(s) a change has to reach, so cross-cutting work is easy to spot: the item sits under the area that owns it, and **Touches** lists everywhere else it lands.

---

## API

_No dedicated API-only items tracked yet. Cross-cutting items that reach `consortium/api` are listed under their owning area and name it in **Touches** (for example, Repository Web UI streaming)._

---

## Client

_No dedicated client-only items tracked yet. Operator-facing work currently lives under Harness and Repository Web UI._

---

## Server

### Hot-Reloading & Hot-Unloading for HTTP-Owning Plugins

**Touches:** `consortium/server` (`AppService`, the root FastAPI/uvicorn app, mount lifespans, path-ownership and auth middleware); bundled plugins that own HTTP surfaces (for example `consortium_mcp`).

#### Current State & Limitations

Plugins can contribute FastAPI routers (`plugin_app_service.include_router`) and ASGI mounts (`plugin_app_service.mount`) during startup. Once startup completes, `AppService.freeze()` attaches all registrations to the FastAPI application, enters mounted ASGI lifespans inside the server's single FastAPI `lifespan` `AsyncExitStack`, and locks further HTTP mutations (`AppConfigurationFrozenError`).

Because of this design, unloading or reloading any plugin that owns HTTP routes or mounts is currently blocked with `PluginRequiresServerRestartError`:

* **Frozen FastAPI routing:** Routes and mounts are added directly to the root `FastAPI` instance before `uvicorn` starts serving and cannot be removed or replaced mid-run.
* **Server-scoped ASGI lifespans:** Mounted ASGI app lifespans (for example, `consortium_mcp`'s `FastMCP` app) are tied to the server-wide `AsyncExitStack` and only exit on full server shutdown.
* **Zombie HTTP surfaces & leaked resources:** Allowing an unload without detaching HTTP registrations would either leave endpoints permanently returning `503 Service Unavailable` (with stale `/openapi.json` entries and leaked references) or route traffic into a torn-down plugin after `on_teardown()` has run.
* **No re-registration after unload:** Even if an HTTP plugin were unloaded, reloading it or reusing its URL prefix would fail against the frozen `AppService`.
* **Workaround today:** HTTP-owning plugins can still be stopped, started, cancelled, and restarted (`stop_plugin_by_plugin_id` / `start_plugin_by_plugin_id`). While stopped, `check_if_plugin_is_running` middleware returns `503 Service Unavailable` for their paths.

#### Goal

Support live unloading, loading, and reloading of HTTP-owning plugins without restarting the Consortium server or dropping the listening socket.

#### What It Will Take

1. **Swappable ASGI Routing Layer**
   * Serve a thin ASGI wrapper (or dynamic plugin dispatcher) behind `uvicorn` so plugin routers and mounts can be added, removed, or atomically swapped without mutating a frozen `FastAPI` instance in place.
2. **Per-Plugin Lifespan Management**
   * Give each mounted ASGI app its own `AsyncExitStack` managed by `AppService` (entered on plugin load, exited on plugin unload) instead of binding all mount lifespans to the server's root lifespan.
3. **In-Flight Request Draining**
   * Track active requests per plugin registration. On unload/reload, immediately reject new requests to that plugin's paths with `503`, wait for in-flight HTTP/SSE/WebSocket requests to drain (with a configurable timeout/force-cancel), and only then exit the plugin's lifespan and run `on_teardown()`.
4. **OpenAPI & Middleware Consistency**
   * Invalidate and rebuild the OpenAPI schema (`/openapi.json`, `/docs`) when plugin routes change, and ensure middleware lookups (`get_owner_for_path`, route-level auth policy resolution) read from a consistent snapshot during swaps.
5. **Cross-Plugin Schema Consumers**
   * Handle plugins that snapshot the parent app's OpenAPI schema at startup (such as `consortium_mcp`'s `FastMCP.from_fastapi(app=parent_app)`), either via a schema-change notification hook or coordinated re-sync/reload.
6. **Transactional Rollback on Reload Failure**
   * If a reloaded plugin fails `on_setup()`, route/namespace validation, or mount lifespan startup, roll back cleanly without leaving partial registrations or broken middleware state.

### Terminal Task Event-Log Immutability

**Touches:** `consortium/server` (`TasksDatabase`, `TaskExecution`, the tasks service); `consortium/framework` (`EventLogger` / `EventLogStore`).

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

### Rename Components to Extensions, with Unified Loading

**Touches:** `consortium/framework`, `consortium/server` (the extension loader and the per-kind `ExtensionKind`s), docs.

Finish the "components" → "extensions" rename across the codebase and docs, and fold the per-kind loading paths into a single unified extension-loading path rather than one per kind. _Design not yet written up._

### Plugin Database Store for All Extension Kinds

**Touches:** `consortium/framework`, `consortium/server` (the extension store).

Make the label-scoped database store currently available to plugins available to every extension kind (agents, listeners, event hooks), through the same `self.services.extension_database_service` surface. _Design not yet written up._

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
