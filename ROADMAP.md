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

Extensions can contribute FastAPI routers (`extension_app.include_router`) and ASGI mounts (`extension_app.mount`) during startup. Each registration has a small app of its own, which `ExtensionDispatcher` calls for the requests under its path. Once startup completes, `AppService.freeze()` locks further HTTP mutations (`AppConfigurationFrozenError`), and each mount's lifespan is entered in a task of its own.

Because of this design, unloading or reloading any extension that owns HTTP routes or mounts is currently blocked with `ExtensionRequiresServerRestartError`:

* **Frozen registrations:** `AppService` accepts no registration after startup, and has no way to replace one while requests are being served.
* **Server-scoped ASGI lifespans:** Mounted ASGI app lifespans (for example, `consortium_mcp`'s `FastMCP` app) run in separate tasks, but are entered together when the server starts and only exit on full server shutdown.
* **Zombie HTTP surfaces & leaked resources:** Allowing an unload without detaching HTTP registrations would either leave endpoints permanently returning `503 Service Unavailable` (with stale `/openapi.json` entries and leaked references) or route traffic into a torn-down plugin after `on_teardown()` has run.
* **No re-registration after unload:** Even if an HTTP plugin were unloaded, reloading it or reusing its URL prefix would fail against the frozen `AppService`.
* **Workaround today:** HTTP-owning plugins can still be stopped, started, cancelled, and restarted (`plugins.stop` / `plugins.start`). While stopped, `ExtensionDispatcher` returns `503 Service Unavailable` for their paths.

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
   * Invalidate and rebuild the OpenAPI schema (`/openapi.json`, `/docs`) when plugin routes change, and ensure the lookup `ExtensionDispatcher` makes for each request (`find_registration_for_path`) reads from a consistent snapshot during swaps.
5. **Cross-Plugin Schema Consumers**
   * Handle plugins that snapshot the parent app's OpenAPI schema at startup (such as `consortium_mcp`, through `get_openapi_schema()`), either via a schema-change notification hook or coordinated re-sync/reload.
6. **Transactional Rollback on Reload Failure**
   * If a reloaded plugin fails `on_setup()`, route/namespace validation, or mount lifespan startup, roll back cleanly without leaving partial registrations or broken middleware state.

### Stopping Everything at the Same Time at Shutdown

**Status:** something to consider, not decided.

**Touches:** `consortium/server` (`Server._server_shutdown_procedure`, `ExtensionsService.shutdown`); `docker-compose.yml` (`stop_grace_period`).

#### Current State & Limitations

At shutdown, listeners, agent generators and plugins are stopped one after another. Each has 10 seconds to stop by default, and 10 more to end once it is cancelled (`server.extensions.timeouts.shutdown`). The limits add up, so a few that are stuck can use up the 60 seconds that Docker Compose allows. The server is then killed before its extensions are torn down.

#### Goal

Have the time a shutdown takes depend on the slowest item, not on how many are stuck.

#### What It Will Take

1. **Listeners and Agent Generators**
   * Stop them all at the same time. They declare no dependencies on each other, but all of them have to end before the first plugin is stopped, because they can use plugins.
2. **Plugins**
   * Keep the dependency order: a plugin is stopped only once every plugin that depends on it has ended. Those that do not depend on each other can be stopped at the same time.
3. **Teardown**
   * Decide whether `on_teardown()` runs at the same time too. It has to follow the dependency order across all kinds of extension, and event hooks still have to receive the events that plugins emit while they tear down.

### Custom Events

**Touches:** `consortium/server` (`EventsService`, `EventsWebsocketService`); `consortium/framework` (`Event`, `BaseEventHook`); `consortium/api` (the event WebSocket models, `WebsocketsEventsAPI`).

#### Current State & Limitations

Only the events in the `EventType` enum exist. An extension cannot announce something of its own, such as a plugin finishing a scan, for event hooks and WebSocket clients to react to:

* **Subscribing is refused:** `EventsService`, `BaseEventHook.subscribe_to_event_type()` and the events WebSocket reject any name that is not an `EventType` member.
* **Triggering does nothing:** `events.trigger()` does not check the name, so a custom event is dropped without an error because nothing can be subscribed to it.
* **Clients cannot read one:** The WebSocket models type event names as `EventType`, so a custom name fails validation.

#### Goal

Let extensions trigger, and anyone subscribe to, events of their own. A custom event is any string that is not already an `EventType` value, with a dictionary as its data.

#### What It Will Take

1. **Accept Any Event Name**
   * Widen the event type from `EventType` to `EventType | str` in the events service, event hooks and WebSocket models. `EventsService` already stores handlers by string.
2. **Protect the Standard Events**
   * Refuse a custom event whose name is an `EventType` value, so that an extension cannot pass one off as a standard event.
3. **Decide How Names Are Discovered**
   * If any string is accepted, a misspelled event name is no longer reported when subscribing, and `get_all_events` cannot list custom events. Having extensions declare their custom events would keep both, at the cost of an extra step.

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

### Standardize Serialized UTC Datetimes on `Z`

#### Current State & Limitations

Object `to_json()` methods format datetimes by hand with `.isoformat()` (`2026-12-23T10:00:00+00:00`), while event log records go through `to_jsonable_python` (`2026-12-23T10:00:00Z`). Tasks, listeners and agent generators embed an event log, so a single payload can contain both formats.

REST responses built from a Pydantic model always come out as `Z`. The mix is visible where `to_json()` output is used directly, such as event payloads delivered to event hooks and the Events WebSocket.

#### Goal

Every datetime in the server's API and event payloads uses the `Z` suffix.

#### What It Will Take

1. Replace the 15 `.isoformat()` calls in these `to_json()` methods with `to_jsonable_python(...)`, which also passes `None` through, so the `if ... is not None else None` guards can go:
   * `consortium/server/objects/repository_objects.py` (4)
   * `consortium/framework/agents/base_agent_generator.py` (3)
   * `consortium/framework/objects/task_objects.py` (3)
   * `consortium/server/objects/agent_objects.py` (2)
   * `consortium/server/objects/user_objects.py` (2)
   * `consortium/framework/listeners/base_listener.py` (1)
2. Change all six files together, after `feat/durable-task-history` merges.
3. Note the change for event hook authors: a hook that compares or slices raw timestamp strings would be affected.

Database storage, local logs, CLI output and standalone components (web UI previews, auto updater, agent source) are out of scope.

### Slow RSA Private Key Loading

**Status:** performance concern, deferred on 31 December 2026.

**Touches:** `consortium/framework` (`rsa_oaep_decrypt`); `consortium/server` (`EncryptionService.decrypt`, `import_keypair`, `import_tls_certificate`).

#### Current State & Limitations

Loading an RSA private key checks that its numbers are sound, which includes testing two large primes. That takes about 0.1 to 0.2 seconds for a 2048-bit key and 0.6 to 1.1 seconds for a 4096-bit key, while the decryption itself takes 5 to 25 milliseconds. The key is loaded again for every `decrypt`, and the server handles nothing else in the meantime. `asyncio.to_thread` does not help, because `cryptography` holds the GIL during the check.

The check is kept for now because it also notices a stored key that has become corrupt.

#### Goal

Decrypting with a stored RSA key does not block the server, and a corrupt key is still noticed.

#### Options

1. **Check each key once per server start:** keep the loaded key in memory. Private keys then stay in memory longer, and a deleted key has to be dropped.
2. **Check in a separate process:** the server stays responsive, but each decrypt takes as long as before, and private keys are passed between processes.
3. **Skip the check for stored keys:** load them with `unsafe_skip_rsa_key_validation=True`, since they were checked when they were imported or generated. Needs another way to notice corruption, such as a stored checksum.

---

## Framework & Extensions

### Creating Agent Generators From a Listener

**Touches:** `consortium/framework` (`BaseListenerTemplate`); `consortium/server` (the agent generators service and API); `consortium/api`; `consortium/client`.

#### Current State & Limitations

An agent template names the listener types it works with (`compatible_listener_types`), but nothing carries a listener's settings over to an agent. The operator has to enter values the listener already has, such as its host and port, again when creating an agent generator, and a mistake produces an agent that cannot connect.

#### Goal

Let an operator pick a listener and create an agent generator for it with the connection parameters filled in.

#### What It Will Take

1. **Listener Template Hook**
   * Add an optional method to `BaseListenerTemplate`, for example `resolve_agent_parameters_from_listener_parameters(agent_type, parameters)`, that returns the agent parameters for a listener's parameters. A template that does not override it does not support this.
2. **API and Client**
   * Expose creating an agent generator from a listener, limited to agent templates that are compatible with the listener's type, and let the operator override the resolved parameters. `agent_templates.get_all_by_compatible_listener_type` already finds those templates.
3. **The Other Way Round (optional)**
   * To start from an agent template and pick or create a listener for it, add `listener_templates.get_all_by_listener_type(listener_type)`. An agent template only names the listener types it works with, and nothing finds the listener templates of a type today. Add it together with its first caller.

### Optional Agent Generator Build Steps

**Touches:** `consortium/framework` (`BaseAgentGenerator`, `BaseAgentGeneratorBuildStep`); `consortium/api` (the agent generator models).

#### Current State & Limitations

A build step that ends as `ERRORED` or `FATAL` always fails the agent generator, and the steps after it do not run. A step that is only nice to have, such as compressing the payload, cannot fail without losing the whole build.

#### Goal

Let a build step declare that the build can go on without it.

#### What It Will Take

1. **Opt-Out Flag**
   * Add an `exit_on_fail` boolean to `BaseAgentGeneratorBuildStep`, `True` by default. When it is `False`, the generator records the failure and runs the next step.
2. **Reporting**
   * Show in the event log and the final status which steps failed, so that a build that completed without one is not mistaken for a clean build. Today it would report "All build steps completed successfully".

### Time Limits an Extension Can Set for Its Own Start, Stop and Cancel

**Touches:** `consortium/framework` (`RunnableLifeCycle`, `BaseListener`, `BasePlugin`, `BaseAgentGenerator`, `BaseAgentGeneratorBuildStep`); `consortium/server` (the listeners, agent generators, plugins and extensions services); the runnable lifecycle docs.

#### Current State & Limitations

A start, stop or cancel that an operator asks for has 30 seconds. The limit is a constant that only the services apply, through `_start_within_time_limit()`, `_stop_within_time_limit()` and `_cancel_within_time_limit()`:

* **No choice for the extension:** A listener that needs two minutes to start cannot say so.
* **No limit for other callers:** A plain `start()`, `stop()` or `cancel()`, such as a plugin that starts a listener or restarts itself, can wait forever.
* **Autostart has a limit of its own:** The start of a plugin that starts when it is loaded is limited by the `timeout` of the load, which is applied separately.

#### Goal

One limit for each operation, applied for every caller, that the framework sets and an extension can change.

#### What It Will Take

1. **Class Attributes**
   * Add `start_timeout`, `stop_timeout` and `cancel_timeout` to `RunnableLifeCycle`, 30 seconds by default and `None` for no limit. They are attributes, as `autostart` is, and not parameters: the server makes the call, so a parameter would not let the extension choose.
   * Apply them in `start()`, `stop()` and `cancel()`, and remove the three `_within_time_limit()` methods. A build step has no limit of its own, because its generator's limit covers it.
2. **Autostart**
   * Use the plugin's `start_timeout` instead of the `timeout` of the load. Plugins start one after another, so one that hangs with a limit of `None` keeps the server from starting.
3. **Limits That Stay With the Server**
   * Keep the limits of a shutdown and an unload, so that no extension can keep the server from stopping.
4. **Documentation**
   * Say what `None` costs: `cancel()` waits for a start or stop under way, so an operator cannot end a run whose `on_stopped()` hangs.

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

* Whether to keep `delete_namespace` and `get_all_namespaces` on `ExtensionStoreService`. Only tests call them today, but an administrator could use `delete_namespace` to remove an extension's stored data.

### Idempotent Subclassing of Normalized Extension Metadata

**Status:** known pre-existing issue, not decided. Surfaced again by the `feature/decouple-agent-handlers` review, December 2026.

**Touches:** `consortium/framework` (`ExtensionMetadata._validate_metadata` / `_as_declared_value`, `BaseAgentHandler`, `BaseAgentTemplate`, `BaseListenerTemplate`, `BaseAgentCapability`).

#### Current State & Limitations

The cause is shared by every kind of extension: the class attribute an author declares and the value the framework uses at runtime are the same attribute. Defining a class overwrites the declaration with the runtime form, so a subclass inherits the runtime form and cannot tell it from something its author wrote. The type coercion gaps in the next item come from the same design, so fix the two together.

An extension base class validates its declared metadata in `__init_subclass__`, then normalizes some attributes into a more convenient runtime form and leaves that form on the class. When a concrete extension is itself subclassed, `__init_subclass__` runs again, re-reads the inherited (already-normalized) value, and re-validates it against the originally declared type. `_as_declared_value` exists to make this round-trip idempotent, but it only reverses the normalizations it knows about — a `version` string coerced to `Version`, a framework specifier to `SpecifierSet`, a dependency entry to `Requirement`, and it recurses into sets — so those fields, and the event hook's `frozenset`, subclass cleanly.

The normalizations that run *after* `_validate_metadata`, turning a declared `set` into a different type, are not reversed, so subclassing a concrete extension that declared any of them fails with `InvalidExtensionConfigurationParameterTypeError`:

* `BaseAgentHandler.capabilities` becomes a dict keyed by the names of its own capability classes. `CapabilityReference` entries go into a separate `capability_references` frozenset. If the parent declares only references, subclassing silently drops them instead of raising the error. The empty dict becomes an empty set and the subclass rebuilds `capability_references` from it.
* `BaseAgentTemplate.options`: `set → dict` keyed by option name.
* `BaseListenerTemplate.options`: `set → dict` keyed by option name.
* `BaseAgentCapability.options`: `set → dict` keyed by option name.
* `BaseAgentCapability.mitre_attack_techniques`: `set[str] → list` of resolved `MitreAttackTechnique` objects.

Two problems affect every kind, including `BasePlugin` and `BaseEventHook`, which otherwise subclass cleanly:

* **The default `name` is inherited as if it were declared.** `name` defaults to `label`, and the default is written to the class. A subclass that sets only a new `label` keeps the parent's label as its `name`.
* **A shared base class cannot be partial.** Every subclass is validated as a complete extension, so a class that holds common code or metadata without a `label` (or a capability without a `name`) raises a missing-parameter error. Only a mixin that does not inherit from the `Base*` class works.

The impact is low: bundled extensions subclass the `Base*` classes directly, not each other, so the broken paths are only reached by subclassing an already-concrete extension (for example to reuse one with a different label) or by sharing a base class between extensions.

#### Goal

Make re-validation on subclass idempotent for every declared attribute, so subclassing a concrete extension works the same as subclassing its base. Decide separately whether a partial base class should be allowed, and how one is marked.

#### Options

1. **Validate against the declared form (preferred so far):** snapshot each attribute's declared value before normalizing it, and have validation read the snapshot, so the value validation sees never changes type. `BaseAgentCapability` validates inline rather than through `_validate_metadata`, so it needs the same treatment. A throwaway prototype used one helper that restores the declared values at the start of each `__init_subclass__`, which replaces `_as_declared_value`. It fixed every case above except the partial base class. The framework, extension, service, server, API and CLI tests passed apart from `test_metadata_validation_survives_revalidation_and_inheritance`, which calls `_validate_metadata` directly and so skips the restore.
2. **Reverse the remaps in `_as_declared_value`:** map a `dict` back to `set(values())` (and the resolved-technique list back to IDs) during validation. Smaller, but fragile, and does not help `BaseAgentCapability`, which bypasses `_as_declared_value`, or the inherited default `name`.

Either way the public attribute must keep its normalized form: the dict shape of `options` / `capabilities` is documented and relied on by task dispatch and `to_json`, so the fix changes how validation reads the attribute, not what consumers see.

### Stricter Extension Metadata Declaration Validation

**Status:** known pre-existing issue, low priority. Surfaced by the `feature/decouple-agent-handlers` review, December 2026.

**Touches:** `consortium/framework` (`ExtensionMetadata._validate_metadata`; the `or set()` normalizations in each kind's `__init_subclass__`).

#### Current State & Limitations

Two gaps let a mis-typed declaration slip past the validation meant to catch it. Both are author mistakes in fully-trusted extension code, so the impact is low, but they defeat the check's purpose:

* **Falsy declarations collapse to empty.** The `cls.<attr> = cls.<attr> or set()` idiom — used for `capabilities`, `options`, `authors`, `extension_dependencies`, `mitre_attack_techniques`, `compatible_listener_types`, `supported_oses` — treats any falsy value like `None`. A declaration of `False`, `0` or `""` silently becomes an empty set instead of being rejected as the wrong type.
* **Coerced values are discarded.** `_validate_metadata` validates with Pydantic, which converts compatible types, but the converted result is not assigned back. The declaration passes while the class attribute keeps its original type. For example, `agent_type = b"abc"` stays `bytes`, `authors = ["x"]` stays a `list`, and a plugin's `autostart = "yes"` stays a `str`.

#### Options

1. Default only `None` to an empty set (`if cls.<attr> is None: cls.<attr> = set()`), so a wrong-typed declaration reaches validation and is rejected.
2. Make the metadata models strict (Pydantic `strict=True`) or assign the validated values back, so the public attributes match their declared types. This is every field, not just the `str` ones.

Apply either consistently across the affected base classes rather than one spot at a time; it shares a file and a mechanism with the normalization/subclassing item above.

### Agent Handler Public Surface

**Status:** deferred, not decided. Surfaced by the `feature/decouple-agent-handlers` review, December 2026.

**Touches:** `consortium/framework` (`BaseAgentHandler`); `consortium/server` (`AgentHandlersService`); `docs/reference` (the agent-handlers service-error reference).

#### Current State & Limitations

* **No `to_json()` / `is_agent_type_registered()`.** Unlike the listener and agent templates, `BaseAgentHandler` has no `to_json()` and `AgentHandlersService` has no `is_agent_type_registered()`. Neither has a caller today: handlers are not serialized over any API route (templates are, which is why they carry `to_json`), and agent-type uniqueness and ownership are checked inline in the registration hooks (`agent_handler_kind`, `agent_template_kind`) and in `agents_service`. Adding either now would be dead code, which `AGENTS.md` forbids.
* **Registration errors in a service reference.** `DuplicateAgentTypeNameError` and `UndeclaredAgentHandlerError` appear in the agent-handlers service-error reference, but both are raised only in the loader's `on_register` hooks, never by a public service method. Whether a load-time registration error belongs in a *service* reference, per the public-surface rule in `writing-documentation.md`, is unresolved — the same question applies to the other kinds' registration errors.

#### What It Will Take

1. Add `to_json()` / `is_agent_type_registered()` only if and when a caller appears (for example an API surface that lists handlers), matching the template conventions.
2. Decide repo-wide whether registration-time errors are documented in service-error references or only in the framework/loader references, and apply that consistently across kinds.

### Extension Test Seams & Call-Convention Consistency

**Status:** hygiene, not decided. Surfaced by the `feature/decouple-agent-handlers` review, December 2026.

**Touches:** `tests/` (extension loader and service tests); `consortium/server` and `consortium/framework` (the `get_extensions` call sites).

#### Current State & Limitations

Three small consistency questions that are only worth acting on repo-wide, not on the newest call sites alone:

* **Hierarchy assertion over behavior.** `test_a_metadata_error_passes_through_the_loader_for_every_kind` asserts only `issubclass(InvalidExtensionLabelError, kind.framework_error)` — a class-hierarchy check, not observable loader behavior. Its behavioral counterpart (a bad-label extension reported as such, not as an internal error) covers only plugin and event hook; agent profile, listener profile and agent handler have no behavioral case. `writing-tests.md` prefers behavior over hierarchy.
* **Private service-injection seam.** Unit tests inject services by assigning the private `_services` attribute directly (20+ sites, an established seam). `writing-tests.md` prefers public construction: decide whether to keep the seam (and document why it is unavoidable) or route through a public construction path.
* **Positional `get_extensions`.** `get_extensions(kind)` is called positionally at every call site, which conflicts with the `AGENTS.md` keyword-argument rule but matches its "match sibling conventions" rule. Pick one and apply it to all call sites rather than per call.

#### Goal

Settle a convention for each and apply it across the suite and call sites, rather than diverging on the newest code.

### Ship the Framework Separately

**Status:** deferred, not decided. The framework no longer imports the server: it describes the services as protocols in `consortium/framework/services`, with their exceptions and the objects they return, and the server implements them.

**Touches:** `pyproject.toml` and the build; `consortium/extensions`; `consortium/framework` (exports); `docs/framework-api`; `tests/architecture_tests`.

#### Current State & Limitations

* **One package:** `consortium.framework` is only installable as part of `consortium`, with everything the server depends on.
* **Nothing stops an extension importing the server:** No bundled extension does, but no test checks it.
* **Some types can only be imported from `consortium.api`:** The framework uses the enums `UserPermissions`, `AgentStatus`, `TaskState`, `State` and `EventLogEntryType` but does not export them, so an extension has to import them from `consortium.api.models.enums`. The persistence and repository web UI plugins do. Other enums from the same module are exported, such as `EventType` from `consortium.framework.event_hooks`.

#### What It Will Take

1. Add an architecture test that stops extensions importing `consortium.server`.
2. Export those enums from the framework, next to the objects that use them (for example `UserPermissions` next to `Role` in `consortium.framework.objects`), and import them from there in the bundled extensions and the docs. They stay defined in `consortium.api`, which the clients use too.
3. Build a distribution with `consortium.framework` and `consortium.api`, and only the dependencies they need. FastAPI, Starlette and SQLAlchemy are only needed for type checking.

#### Constraints

* Keep `self.services` as the only way to reach the server.
* This is about stability, not security. Extensions are fully trusted.

### Tunneling and Pivoting Service

**Status:** something to consider, not decided.

**Touches:** `consortium/framework` (`TunnelsServiceProtocol`, `OpenTunnel`, tunnel frames and objects, `ExtensionServicesProtocol`); `consortium/server` (`TunnelsService`, `AgentsService` cleanup on deregister/delete, REST routes and permissions); `consortium/api`; `consortium/client`; `consortium/harness`; agent extensions.

#### Current State & Limitations

`ChannelsService` provides low-level bidirectional streams between server-side code and an attached client, and `prototype/peer-routing` explores C2-layer agent-to-agent routing. There is no shared framework service for network pivoting: SOCKS4/5 proxies, local port forwards (operator to one fixed internal target) and reverse port forwards (internal target back to a server-side destination):

* **Duplicated networking in every agent profile:** Without a shared service, each agent handler would have to implement its own RFC 1928 SOCKS5 server, `asyncio` TCP accept loops, half-close handling, backpressure and reverse-forward dialers.
* **No central port ownership or cleanup:** Server listening ports are a shared host resource. Tunnels buried inside individual capabilities risk port collisions across agents and operators, lack bind-address policy enforcement and can leak bound sockets if an agent disconnects or is deleted.
* **No shared visibility or RBAC:** Operators, plugins and the harness cannot list, inspect or close active tunnels uniformly across different agent types, nor gate port binding with dedicated permissions.

#### Goal

Provide a transport-agnostic `TunnelsService` on `self.services.tunnels` that owns server-side sockets, SOCKS5 handshakes, stream multiplexing, accounting, RBAC and teardown, while agent capabilities only shuttle multiplexed stream frames to and from the remote agent.

#### What It Will Take

1. **Multiplexed Frame Vocabulary**
   * Define a small set of stream frames shared across all tunnel modes: `StreamOpen(stream_id, host, port)`, `StreamOpened(stream_id, ok, error)`, `StreamData(stream_id, data)` and `StreamClose(stream_id)`.
   * Agents never need to implement SOCKS5: local forwards and SOCKS5 use the same remote dialer primitive, and reverse forwards add a remote listener that emits `StreamOpen` frames inbound.
2. **Service Protocol and Capability Handle**
   * Expose `open_socks5()`, `open_local_forward()` and `open_reverse_forward()` on `TunnelsServiceProtocol`, each returning an `OpenTunnel` handle with `next_outbound()`, `push_inbound()` and `close()`.
   * Expose `get()`, `get_all()`, `close()` and `close_for_agent()` for management over the REST API, REPL, plugins and harness, emitting `TUNNEL_OPENED` and `TUNNEL_CLOSED` events.
3. **Backpressure and Lifecycle Ownership**
   * Bound per-stream data buffers (similar to `ChannelsService`'s `MemoryBoundedBuffer`) so fast local tools pause reading rather than exhausting server memory over slow beacons.
   * Close all tunnels owned by an agent automatically when that agent deregisters or is deleted, and on server shutdown.
4. **Optional Client-Side Binding**
   * Allow a tunnel's multiplexed stream to terminate either at a server-bound TCP socket or over a `ChannelsService` WebSocket channel so an operator can bind the SOCKS or local forward port directly on their own machine.

#### Decide at the Same Time

* Whether each tunnel is owned by its own running capability task (cancelling the task closes the tunnel and closing the tunnel ends the task) or whether an agent can also multiplex multiple tunnels through a single long-lived control task.

### Hosts and Targets Inventory Service

**Status:** something to consider, not decided.

**Touches:** `consortium/framework` (`HostsServiceProtocol`, host/service objects, `ExtensionServicesProtocol`); `consortium/server` (`HostsService`, SQL persistence, REST routes and permissions); `consortium/api`; `consortium/client`; `consortium/harness`.

#### Current State & Limitations

Host information (`hostname`, `local_ip`, `remote_ip`, `os`, `arch`) currently lives only on live `Agent` objects and disappears when an agent is deregistered or deleted. `CredentialsService` records only a free-form `host: str | None` on sightings, and recon capabilities (such as port scans, ARP or directory enumeration) have no shared durable place to store discovered hosts or open services.

#### Goal

Provide a deduplicated, SQL-backed `HostsService` (a sibling to `CredentialsService`) so agent registration hooks, recon capabilities, lateral-movement capabilities, external imports and the harness share one durable view of discovered hosts, interfaces and open ports/services.

#### What It Will Take

1. **Flat Deduplicated Domain Model**
   * Model `Host` records (identifiers, OS/arch metadata, tags and free-form `host_data`), associated network interfaces and open ports/services, and provenance sightings (`agent_id`, `task_id`, `artifact_id`, `origin`).
   * Keep the model flat and focused on host/service inventory rather than building a full graph or Active Directory attack-path engine, which belongs in a plugin or external tool.
2. **Service, Persistence and Events**
   * Add SQL tables, deduplicating ingest (`create` / `create_many`), filtering (`get_all`), updates and deletion, emitting `HOST_CREATED`, `HOST_UPDATED` and `HOST_DELETED` events.
3. **API, Client and Harness Exposure**
   * Expose CRUD and search over REST, the REPL client and the agentic harness.

### Indicators and Host Footprints Service

**Status:** something to consider, not decided.

**Touches:** `consortium/framework` (`IndicatorsServiceProtocol`, indicator objects, `ExtensionServicesProtocol`); `consortium/server` (`IndicatorsService`, SQL persistence, REST routes and permissions); `consortium/api`; `consortium/client`; `consortium/harness`.

#### Current State & Limitations

Consortium tracks operator actions through durable task history (with MITRE ATT&CK techniques on capabilities) and tracks collected files through `ArtifactsService`, but it has no structured record of what was left behind or modified on target hosts: dropped files (path, host, SHA-256, optional `payload_id`/`asset_id`), registry keys, scheduled tasks, created services or accounts and persistence hooks. Reconstructing a cleanup checklist or purple-team IOC table requires reading raw task logs.

#### Goal

Provide a durable `IndicatorsService` where upload, staging, persistence and lateral-movement capabilities (as well as operators) record host modifications with provenance and cleanup state.

#### What It Will Take

1. **Indicator Model and Lifecycle**
   * Record indicator kind (file, registry key, scheduled task, service, account, persistence hook or custom), target host, locator/value, optional hash, provenance (`agent_id`, `task_id`, `payload_id`, `asset_id`, MITRE ATT&CK techniques), free-form metadata and status (`ACTIVE`, `CLEANED_UP`, `VERIFIED_REMOVED`).
2. **Service, Persistence and Events**
   * Store records in SQL with filtering by host, agent, kind and status, emitting lifecycle events so plugins and reporting hooks can react or export IOC tables.
3. **API and Client Exposure**
   * Expose listing, manual creation, status transitions and export over REST and the REPL client.

### Scope and Guardrails Service

**Status:** something to consider, not decided.

**Touches:** `consortium/framework` (`ScopeServiceProtocol`, scope rule objects, `ExtensionServicesProtocol`); `consortium/server` (`ScopeService`, SQL persistence, REST routes and permissions); `consortium/api`; `consortium/client`; `consortium/harness`.

#### Current State & Limitations

Engagement boundaries (allowed and excluded CIDRs, hostnames/domains, active operational time windows and default kill-dates) are not stored anywhere on the server. Each extension, generator or operator enforces scope ad hoc, and the harness's permission rules can filter by tool and ATT&CK technique but have no shared engagement scope to check targets against.

#### Goal

Provide an opt-in, queryable `ScopeService` that holds the engagement's scope rules and kill-date defaults so extensions and clients can check targets against one source of truth without hardcoding enforcement policy into the core.

#### What It Will Take

1. **Scope Rules and Query Helpers**
   * Store allowed and excluded CIDRs, IP ranges, domains/hostnames, operational time windows and default kill-dates, with query helpers such as `is_in_scope()` and `is_within_window()`.
   * Keep consumption opt-in (consistent with separating mechanism from policy): `ON_REGISTERED` agent hooks can auto-deny out-of-scope callbacks, agent generators can read default kill-dates, and capabilities or the harness can check targets before acting.
2. **Persistence, Events and API**
   * Persist rules in SQL, emit change events and expose management over REST and the REPL client with dedicated RBAC permissions.

### Peer Routing Service

**Status:** something to consider, not decided. Explored in the `prototype/peer-routing` worktree.

**Touches:** `consortium/framework` (routing service protocol and peer link objects, `ExtensionServicesProtocol`); `consortium/server` (`AgentsService`, `ListenersService`, routing service, REST routes and events); `consortium/api`; `consortium/client`; listener and agent extensions.

#### Current State & Limitations

Every registered agent currently communicates directly through a single server-side listener. Chained peer-to-peer agents (for example an internal SMB, TCP or named-pipe agent relaying traffic through an egress agent) have no shared routing table or link graph in the framework; `prototype/peer-routing` is an early standalone prototype of that model.

#### Goal

Promote the peer-routing design into a first-class service on `self.services` so any listener or agent handler can participate in multi-hop agent routing and clients, UIs and the harness can inspect the parent-child link topology uniformly.

#### What It Will Take

1. **Routing Table and Link Lifecycle**
   * Track parent-child links between agents, hop paths and route updates when intermediate agents disconnect or re-link, emitting topology events.
2. **Listener and Agent Handler Integration**
   * Define how egress listeners and parent agents forward wrapped task/output messages for child peers without coupling listeners to a single agent family.
3. **API and Client Exposure**
   * Expose peer links and topology inspection over REST, the REPL client and the harness.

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

* **Basic system prompt:** The built-in prompt explains servers, agents, capabilities and the workspace, but gives no guidance on multi-server conventions, OPSEC discipline or background jobs.
* **Opaque turn execution:** `Engine.arun()` blocks on `ainvoke()` while the UI shows only a generic `Thinking…` spinner. Safe tool calls execute silently without surfacing progress or failures until the turn completes, and assistant replies are not streamed incrementally.
* **No MCP client integration:** Permission rules already anticipate `mcp_*` tool patterns, but the harness cannot yet configure or load external MCP servers.
* **In-memory-only conversation state:** Conversation history lives only in memory (`InMemorySaver` and `Engine._history`) and is lost on exit, with no way to resume sessions, manually compact context, or view token usage.
* **No ambient server event feed:** `wait_for_task` connects to the events WebSocket on demand, but connected servers do not maintain a background subscription to surface new agent check-ins, listener/generator state changes, or completed async tasks automatically.
* **Limited provider and inspection ergonomics:** Only `ollama`, `openai`, and `anthropic` providers are supported, the active model cannot be switched at runtime, and there are no built-in slash commands to inspect loaded tools, test permission rules, or review audit entries.

#### Goal

Turn the harness from an early prototype into a transparent, extensible, session-capable operator interface for Consortium.

#### What It Will Take

1. **System Prompt & Operator Instructions**
   * Extend the built-in system prompt to multi-server usage, OPSEC/tasking conventions, background jobs, and transfer rules.
   * Support custom instructions that add to the built-in prompt instead of replacing it, and prompt files.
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
