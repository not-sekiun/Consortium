# Unified Extension Loader and Component-to-Extension Rename Plan

Status: Proposed implementation specification. Implementation has not started.

Baseline branch: `fix/code-review-fixes` (worktree `.worktrees/unified-extension-loader`, branch `feature/unified-extension-loader`).

Prerequisites:
- Merge or cherry-pick commit `8ea55d10` (`feat(components): validate component manifests with Pydantic and support optional types`) from `feature/unified-cli`.

Related plans:
- [Existing CLI implementation plan](../CLI_IMPLEMENTATION_PLAN.md)
- [Agentic extension development plan](03_AGENTIC_EXTENSION_DEVELOPMENT_PLAN.md)

---

## 1. Purpose and Goals

Consortium currently loads its four extension kinds (listener profiles, agent profiles, event hooks, and plugins) in four isolated startup passes with four isolated registries. Only `PluginsService` runs topological dependency sorting, each registry validates labels and dependencies only within its own kind, and startup/shutdown ordering relies on implicit category order rather than declared dependencies.

This plan specifies:
1. **Renaming "component" to "extension"** across the framework, server, CLI, documentation, and tests so the codebase uses one consistent domain term (aligned with `plans/03_AGENTIC_EXTENSION_DEVELOPMENT_PLAN.md`).
2. **Unifying extension loading under a single `* -> *` dependency model** so any extension (listener profile, agent profile, event hook, or plugin) can declare dependencies on any other extension by globally unique label.
3. **Splitting server startup into three explicit stages** (Register and Setup, Autostart Plugins, `START_SERVER`) and reversing shutdown order so cross-kind dependencies, persistence plugins, event hooks, and HTTP-contributing plugins work deterministically without priority hacks.
4. **Establishing clear concurrency, failure, unload, and hot-reload invariants** consistent with `AGENTS.md` (opt-in complexity, simplest direct mechanism, no compatibility shims, fail loudly).

---

## 2. Architecture Decisions and Rationale

### 2.1 Dependency Scope: Any Extension to Any Extension (`* -> *`)

Four models were evaluated:

| Model | Verdict | Reasoning |
|---|---|---|
| **Any extension -> any extension (`* -> *`) with 3-stage lifecycle** | **Selected** | Purest mental model (all four kinds are extensions in one label space), supports natural cross-kind dependencies (e.g., a listener, agent, or event hook depending on a shared-service plugin such as a Terminal UI, TLS/vault provider, or shared transport; an agent profile depending on another agent profile for string `agent_type` resolution; a plugin depending on an event hook), and costs roughly the same as phased loading (one `graphlib` sort, no direction-restriction rules). |
| Unidirectional fixed phases (`listeners -> agents -> hooks -> plugins`) | Rejected | Forbids listeners, agents, and event hooks from depending on plugins, ruling out the most natural shared-service plugin dependencies. |
| Everything -> plugins only (`* -> plugin`) | Rejected | Once listeners/agents/hooks can depend on plugins, fixed category phases are already broken and cross-kind graph sorting is required anyway, yet `agent -> agent` and `plugin -> event-hook` are still artificially forbidden. |
| Within-category only | Rejected | An accidental artifact of the current siloed loaders rather than an intentional design. |

### 2.2 Declarative Dependencies vs. Implicit Runtime Lookup

Declarative `extension_dependencies` (formerly `component_dependencies`) is **retained**, not replaced by implicit runtime lookup:
- **Load order cannot be guaranteed by extension authors.** Discovery order is filesystem-dependent; without declarations, an extension that calls `get_plugins_by_label(...)` during `on_setup()` suffers order-dependent heisenbugs across OSes and directory renames.
- **Declaration and runtime lookup are complementary, not alternatives:** the declaration guarantees the target is registered first with a compatible version and blocks unsafe unloads; runtime lookup (`self.services.<domain>_service.get_*_by_label(...)`) retrieves the handle.
- **Opt-in complexity:** extensions that declare no dependencies pay zero overhead.
- **No service locator, no automatic handle injection, and no `PLUGIN_LOADED`/`PLUGIN_STARTED` coordination events** will be added.

Motivating extension-point pattern (for example, a shared Terminal UI plugin with command-registering plugins, plus existing consumer `auto_updater`):
- The provider plugin initializes its command registry in `on_setup()` (not `on_started()`), so dependents work even if `autostart = False`.
- Dependent plugins declare `extension_dependencies = {"<provider_label>>=1.0"}`, look up the provider in `on_setup()`, push registrations via `provider.register_command(owner=self, ...)`, and deregister in `on_teardown()` via `provider.deregister_commands(owner=self)`.
- Dependents must avoid importing the provider plugin's Python module directly (because `importlib.reload` creates new class objects and breaks `isinstance` checks); use duck typing or a `typing.Protocol`.

### 2.3 Readiness Semantics

- **"Ready" means registered (`on_setup` completed), not `State.RUNNING`.**
- Requiring `State.RUNNING` would force cascading stop/start propagation and prevent non-autostart plugins from acting as dependencies.
- `ComponentDependencyNotRunningError` (currently unused and duplicated across five exception modules) is **deleted**.
- Documentation must state that dependents of a plugin must handle the case where that plugin is registered but currently stopped or failed.

### 2.4 Cycle Handling

- **Skip only the cyclic subgraph and its transitive dependents; do not abort loading all extensions.**
- Using `graphlib.TopologicalSorter`'s `prepare()` / `get_ready()` (or Kahn's algorithm) isolates unprocessed nodes as exactly the cycle members and their transitive dependents, logging each with its cycle path while loading all healthy extensions.

### 2.5 Directory Layout and Manifest `type`

- **Keep the four category directories (`consortium/extensions/{listeners,agents,event_hooks,plugins}/`) as the source of truth for extension type.**
- When `manifest.json` includes the optional `"type"` field (`"listener"`, `"agent"`, `"event-hook"`, `"plugin"`), it must match the enclosing category directory; mismatches fail manifest validation.
- This keeps server discovery aligned with `server_extension_dependency_syncer.py` and `consortium/cli/operations/` (on `feature/unified-cli`) so there is a single source of truth for extension categorization.

### 2.6 Single Unified `ExtensionLabelIndex` vs. Collapsed Registry

- **Keep the four thin domain loaders and registries** so domain-specific exception types (`Plugin*Error`, `EventHook*Error`, `ListenerProfile*Error`, `AgentProfile*Error`) continue to be raised directly without a remapping layer or redundant typed wrapper views.
- **Inject one shared `ExtensionLabelIndex`** (holding the global `label -> extension` map, in-flight reservations, and one `asyncio.Lock`) into all four registries, all constructed centrally in `build_server_services()`.
- **Introduce a thin `ExtensionsService` coordinator** that owns unified startup loading and reverse-order shutdown.
- **Remove all 12 per-category batch methods** (`load_framework_*`, `unload_framework_*`, `reload_framework_*`) on `PluginsService`, `EventHooksService`, `ListenerProfilesService`, and `AgentProfilesService` per `AGENTS.md` (no redundant surfaces; category-wide unload/reload breaks once dependencies cross kinds). Keep single-extension `load`/`unload`/`reload` methods on the four domain services.

---

## 3. Target Lifecycle: 3-Stage Startup and Reverse-Order Shutdown

Earlier analysis showed that a naive single-pass `* -> *` load loop breaks implicit startup couplings:
1. `persistent_listeners` and `persistent_agent_generators` currently restore and start listeners/generators in `on_started()`, which can race both template registration (when a listener template depends on a plugin) and dependent plugins' `on_started()`.
2. Event hooks expect to be subscribed before startup-restored listeners emit `LISTENER_CREATED`/`LISTENER_STARTED` events.
3. On shutdown, `server.py` currently stops all listeners and agent generators *before* stopping plugins, so `persistent_listeners.on_stopped()` always records `previously_running = False`, and stopping plugins before listeners would pull a plugin dependency out from under live listeners.

Splitting setup, autostart, and server-lifecycle events resolves all three couplings cleanly without kind-priority hacks:

### 3.1 Startup Sequence (`Server._server_startup_procedure` + `ExtensionsService.load_framework_extensions`)

```text
Database start
  -> Load repository metadata (payloads, assets, artifacts)
  -> Discover extensions across the 4 category directories
  -> Build single * -> * dependency graph (global label check, cycle isolation)
  -> Stage 1: Register and run on_setup() in topological order
  -> Stage 2: Start autostart plugins in topological order
  -> Freeze HTTP application (app_service.freeze())
  -> Stage 3: Emit START_SERVER event (persistence plugins restore runtime objects)
  -> Serve HTTP application (app_service.serve())
```

Details per stage:
- **Pre-load (Repository Metadata):** `payloads_service`, `assets_service`, and `artifacts_service` load metadata *before* extension loading so any extension can query repositories during `on_setup()` or `on_started()`.
- **Discovery and Graph Resolution:**
  - Scan each category directory using `rglob("manifest.json")` (instead of `rglob("*")`), delegating instantiation to that category's domain loader.
  - Detect duplicate labels upfront across the entire batch and against already-loaded extensions (fixing the current silent dict-collapse bug in `resolve_component_load_order()`).
  - Validate all `extension_dependencies` against `already_loaded + batch`, prune transitive dependents of invalid extensions using a `set` (replacing the O(n^3) linear scan), and isolate cycles without aborting healthy extensions.
  - Feed nodes to `graphlib` in a deterministic order (sorted by `(category, label)`) so load order is reproducible across filesystems, while correctness never relies on tie-breaking.
- **Stage 1 (Register and Setup, in topological order):**
  - **Listener profiles:** register profile.
  - **Agent profiles:** resolve string `agent_type` reference against already-registered profiles (requiring the referencing profile to declare the defining profile in `extension_dependencies`), validate no duplicate `BaseAgentType` name collision, then register profile.
  - **Event hooks:** subscribe declared event types and run `on_setup()` (rolling back subscriptions on failure).
  - **Plugins:** bind plugin services (`app_service`, `plugin_store_service`) and run `on_setup()` (do **not** call `plugin.start()` yet).
  - If any extension fails in Stage 1, it is **not** committed to the registry/label index, so downstream dependents fail dependency validation automatically.
  - HTTP registration failures in a plugin's `on_setup()` still propagate via `_raise_if_http_startup_failed` to abort server startup.
- **Stage 2 (Autostart Plugins, in topological order):**
  - For each registered plugin with `autostart = True`, run `await asyncio.wait_for(plugin.start(), timeout=...)`.
  - **No rollback on start failure:** if `start()` fails (raises a signal error -> `INITIALIZED`, or unhandled error -> `FATAL`), the plugin **remains registered** in that state with no teardown and no cascading unload of Stage 1 dependents. Remove the autostart rollback block in `PluginRegistryService._component_load_procedure` so batch startup and single-plugin `load_plugin()` have identical semantics.
  - HTTP-contributing plugin failures during `start()` still propagate to abort startup before serving.
- **Freeze HTTP App:** `app_service.freeze()` runs after Stage 2 and before Stage 3 (`START_SERVER`) so no event handler can mutate routes after startup setup.
- **Stage 3 (`START_SERVER` Event):**
  - `persistent_listeners` and `persistent_agent_generators` subscribe to `START_SERVER` and `STOP_SERVER` in `on_setup()` (via `self.services.events_service`) and deregister in `on_teardown()`.
  - Their `START_SERVER` handlers restore saved listeners and agent generators after every template, event hook, and autostart plugin is live.

### 3.2 Shutdown Sequence (`Server._server_shutdown_procedure` + `ExtensionsService.shutdown_framework_extensions`)

```text
Mark server shutting down
  -> 1. Emit STOP_SERVER (persistence plugins snapshot running listeners and generators)
  -> 2. Stop all running listeners and agent generators
  -> 3. Stop all running plugins in reverse topological dependency order
  -> 4. Tear down all plugins and event hooks in reverse Stage 1 registration order
  -> 5. Complete logger
  -> 6. Stop database
```

Key improvements over current shutdown:
- `persistent_listeners` and `persistent_agent_generators` record state on `STOP_SERVER` while listeners and generators are still running (fixing the bug where `previously_running` is always saved as `False`).
- Live listeners and agent generators stop *before* any plugin they depend on stops.
- Plugins stop in reverse dependency order, and plugins + event hooks tear down in reverse registration order (fixing the current omission where event hooks are never torn down at shutdown).

### 3.3 Extension Author Lifecycle Contract

Document these explicit rules for extension authors:
1. `__init__` must only declare metadata/attributes and never query other extensions (instantiation happens during discovery, prior to dependency sorting).
2. `on_setup()` must only register internal state, routes, event subscriptions, or extension-point registrations; active background or runtime-object work belongs in `on_started()`/`on_running()` or a `START_SERVER` handler.
3. `on_teardown()` must clean up registrations created in `on_setup()` (e.g., deregistering commands from a provider plugin or unsubscribing manually added event handlers).

---

## 4. Concurrency, Label Index, and Dependency Validation

### 4.1 `ExtensionLabelIndex` and Reserve-Then-Commit Locking

Holding a global `asyncio.Lock` across `await on_setup()` or `await plugin.start()` (which can have `timeout=None` or invoke another service) risks blocking all extension operations or deadlocking. Instead, `ExtensionLabelIndex` uses **reserve-then-commit**:

1. **Reserve (under lock):**
   - Verify extension ID is not registered or reserved.
   - Verify `extension.label` is not registered or reserved in the global label map.
   - Verify every entry in `extension.extension_dependencies` matches a **committed** (not merely reserved) extension in the global label map with a compatible version.
   - Record `(extension_id, label)` as reserved and release the lock.
2. **Execute (lock released):**
   - Run `_extension_load_procedure` (for example, `on_setup()`, event subscription, C2 type checks).
3. **Commit or Release (under lock):**
   - On success: move `(extension_id, label)` from reserved to committed (and record its dependency edges / load sequence order).
   - On failure: remove the reservation.

### 4.2 Unload Protection (Under the Same Lock)

Before running `_extension_unload_procedure`:
- Acquire the `ExtensionLabelIndex` lock and check whether any **committed or reserved** extension declares a dependency on `extension.label`.
- If any dependent exists, fail loudly with `ExtensionHasDependentsError` (subclassable per domain, listing the dependent labels/IDs) and do not unload.
- Mark the extension as unloading/reserved-for-unload under the lock so a concurrent load cannot validate against an extension mid-teardown; release lock while awaiting `stop()`/`on_teardown()`; remove from the index on completion (or clear the unloading flag on aborted non-forced unload).

### 4.3 Label and Dependency Specifier Validation

- **Exact label matching:** labels are matched by exact string equality (not PEP 503 normalization where `-`, `_`, and `.` fold together).
- **Tighten metadata validation (`ExtensionMetadata._validate_metadata`):**
  - Validate that `label` itself is a valid dependency target identifier (matching `[A-Za-z0-9._-]+`, starting and ending with an alphanumeric character) so every extension can be referenced cleanly in `extension_dependencies`.
  - When parsing `extension_dependencies` entries with `packaging.requirements.Requirement`, reject entries containing PEP 508 extras (`[extra]`), environment markers (`; python_version < ...`), or direct URLs (`@ https://...`), raising the invalid-dependency-specifier framework error instead of silently ignoring them.

---

## 5. Hot-Reload Policy

1. **Leaf extensions (no active dependents):** hot-reload works cleanly via single-extension `reload_*_by_*_id`: stop/teardown (deregistering from any provider) -> reload from disk -> setup/start (re-registering with the provider).
2. **Base extensions with active dependents:** single-extension `unload` and `reload` **refuse** with `ExtensionHasDependentsError` (same boundary as `PluginRequiresServerRestartError` for HTTP plugins). Operators either unload dependents first, or restart the server.
3. **No in-place swapping underneath live dependents:** swapping a provider instance without tearing down and setting up its dependents wipes pushed registrations (e.g., an empty Terminal UI command registry) and breaks class identity across `importlib.reload`.
4. **Deferred opt-in cascading reload:** do **not** implement cascading subgraph reload until an operator REST API or CLI exposes hot-reload and demonstrates a real need. Because `ExtensionsService` owns the global dependency graph and lock, adding an opt-in `reload_extension(..., cascade=True)` later (preflight HTTP-plugin check -> reverse-order unload -> forward-order reload/setup/restart) is purely additive.
5. **Module reload hygiene (when reloading from disk):** evict all `sys.modules` entries whose source file resides inside the extension's directory (not only the top-level entry-point module) before re-importing, so multi-file extensions do not run mixed old and new code.

---

## 6. Component-to-Extension Rename Specification

Per `AGENTS.md`, this rename is a **clean break with zero compatibility shims or redundant wrapper properties**. All references, callers, tests, scripts, and documentation are updated together in a dedicated mechanical phase (no behavior changes mixed into the rename diff).

### 6.1 Directory and File Renames

| Current Path | New Path |
|---|---|
| `consortium/components/` (and `listeners/`, `agents/`, `event_hooks/`, `plugins/`) | `consortium/extensions/` (keeping the 4 category subdirs) |
| `consortium/framework/_core/components/` | `consortium/framework/_core/extensions/` |
| `consortium/framework/_core/components/component_life_cycle.py` | `consortium/framework/_core/extensions/extension_life_cycle.py` |
| `consortium/framework/_core/components/component_metadata.py` | `consortium/framework/_core/extensions/extension_metadata.py` |
| `consortium/framework/_core/components/component_services_mixin.py` | `consortium/framework/_core/extensions/extension_services_mixin.py` |
| `consortium/framework/_core/components/component_status.py` | `consortium/framework/_core/extensions/extension_status.py` |
| `consortium/framework/_core/framework_exceptions/components_framework_exceptions.py` | `consortium/framework/_core/framework_exceptions/extensions_framework_exceptions.py` |
| `consortium/framework/signal_exceptions/_component_signal_exceptions.py` | `consortium/framework/signal_exceptions/_extension_signal_exceptions.py` |
| `consortium/server/exceptions/service_exceptions/components_service_exceptions.py` | `consortium/server/exceptions/service_exceptions/extensions_service_exceptions.py` |
| `consortium/server/models/component_models.py` | `consortium/server/models/extension_models.py` |
| `consortium/server/server_component_dependency_syncer.py` | `consortium/server/server_extension_dependency_syncer.py` |
| `consortium/server/services/component_loader_services/` | `consortium/server/services/extension_loader_services/` |
| `consortium/server/services/component_loader_services/component_loader_service.py` | `consortium/server/services/extension_loader_services/extension_loader_service.py` |
| `consortium/server/services/component_registry_services/` | `consortium/server/services/extension_registry_services/` |
| `consortium/server/services/component_registry_services/component_registry_service.py` | `consortium/server/services/extension_registry_services/extension_registry_service.py` |
| `scripts/manage_components.py` (or `consortium/cli/commands/component.py`, `operations/components.py`, `ui/component_browser.py` once `feature/unified-cli` merges) | `scripts/manage_extensions.py` (or `extension` / `extensions` in `consortium/cli/`) |
| `docs/framework-reference/exceptions/framework-exceptions/components-framework-errors.md` | `docs/framework-reference/exceptions/framework-exceptions/extensions-framework-errors.md` |
| `docs/framework-reference/exceptions/service-exceptions/components-service-errors.md` | `docs/framework-reference/exceptions/service-exceptions/extensions-service-errors.md` |
| `docs/scripts/manage-components.md` | `docs/scripts/manage-extensions.md` |
| `tests/framework_tests/components_framework_tests/test_components.py` | `tests/framework_tests/extensions_framework_tests/test_extensions.py` |
| `tests/services_tests/test_component_loader_service.py` | `tests/services_tests/test_extension_loader_service.py` |
| `tests/services_tests/test_component_registry_service.py` | `tests/services_tests/test_extension_registry_service.py` |
| `tests/services_tests/test_component_manifest_compatibility.py` (from `8ea55d10`) | `tests/services_tests/test_extension_manifest_compatibility.py` |
| `tests/api_tests/framework_components_json_response_schemas.py` | `tests/api_tests/framework_extensions_json_response_schemas.py` |

### 6.2 Core Symbol, Field, Config, and Error Code Renames

- **Metadata and models:**
  - `ComponentMetadata`, `ComponentMetadataModel`, `ComponentMetadataExceptions` -> `ExtensionMetadata`, `ExtensionMetadataModel`, `ExtensionMetadataExceptions`
  - `component_dependencies` -> `extension_dependencies` (on `ExtensionMetadata`, `ListenerProfile`, `AgentProfile`, `to_dict()`, docs, and tests)
  - `ComponentManifestModel`, `ComponentType` -> `ExtensionManifestModel`, `ExtensionType`
- **Services and wiring:**
  - `ComponentServices` / `to_component_services()` / `get_component_services` -> `ExtensionServices` / `to_extension_services()` / `get_extension_services`
  - `PathsService.components_directory` -> `PathsService.extensions_directory`
  - `ComponentLoaderService`, `ComponentLoadingExceptions` -> `ExtensionLoaderService`, `ExtensionLoadingExceptions`
  - `ComponentRegistryService` -> `ExtensionRegistryService`
  - `server_reloader.py` watched paths -> `consortium/extensions/{listeners,agents,event_hooks,plugins}`
  - `pyproject.toml` `[tool.uv.workspace].members` paths -> `consortium/extensions/...`
- **Exceptions and machine-readable `code` strings:**
  - `ComponentsFrameworkError` / `Component*Error` -> `ExtensionsFrameworkError` / `Extension*Error`
  - `ComponentsServiceError` / `Component*Error` -> `ExtensionsServiceError` / `Extension*Error`
  - Domain subclasses updated consistently (e.g., `PluginDependsOnInvalidExtensionDependencyError`, `EventHookDependsOnInvalidExtensionDependencyError`, etc.)
  - Error `code` attributes updated from `COMPONENT_*` / `COMPONENTS_*` to `EXTENSION_*` / `EXTENSIONS_*` (and any API schema/test assertions updated in lockstep).
- **Explicit non-targets (do NOT rename):**
  - OpenAPI `components.schemas` in `consortium/server/server.py`
  - Third-party symbols such as `FastMCPComponent` in `consortium_mcp`
  - Generic English prose unrelated to Consortium extensions (e.g., URL components, UI widget components)

---

## 7. Additional Bugs and Cleanups Folded Into Prerequisite Phases

Findings verified in the current codebase that should be resolved cleanly before or alongside unification:
1. **`C2TypesService` string `agent_type` resolution and compatible reverse index:**
   - Currently `AgentProfilesService.load_agent_profile()` registers the profile first and only then calls `_resolve_agent_type_references()`, whose errors (`DuplicateAgentTypeNameError`, `UnresolvableAgentTypeReferenceError`) escape the per-profile `except` block, leaving a half-registered profile and aborting startup. Resolve string `agent_type` references *during* registration (using an explicit `agent -> agent` dependency) so failed profiles never register.
   - `BaseListenerType.registered_compatible_agent_types` is a mutable class-level set that is only added to and never cleared when an agent profile unloads. Compute compatible agent types dynamically on read in `C2TypesService` (after verifying all API models/tests that inspect `listener_type.registered_compatible_agent_types` and updating them cleanly so no stale class-level set remains).
2. **`resolve_component_load_order()` bugs:**
   - Silent duplicate-label collapse in dict comprehensions.
   - O(n^3) invalid-dependency pruning loop (`in_skipped_components` linear scan inside `while True`).
   - Whole-batch abort on `graphlib.CycleError`.
   - `rglob("*")` scanning every file instead of `rglob("manifest.json")`.
3. **Inconsistent registry construction:**
   - `PluginsService` and `EventHooksService` construct their own loaders and registries internally, while listener and agent profile registries are constructed in `build_server_services()`. Move all four into `build_server_services()` so the shared `ExtensionLabelIndex` can be injected cleanly.
4. **Loader generic type mismatch:**
   - `AgentProfileLoaderService` and `ListenerProfileLoaderService` currently inherit `ComponentLoaderService[BaseAgentTemplate]` / `ComponentLoaderService[BaseListenerTemplate]` while returning `AgentProfile` / `ListenerProfile`. Parameterize `ExtensionLoaderService[EntryPointT, LoadedExtensionT]` (or cleanly type `_assemble_extension`) to eliminate the type mismatch.
5. **Incidental bugs verified in code:**
   - `consortium/components/plugins/auto_updater/plugin.py:106` references `self.services.consortium_paths_service`, which does not exist on `ComponentServices` (should be `self.services.paths_service`).
   - `ComponentRegistryService.unload_component_by_component_id()` returns `None`, causing domain service log statements (`"Unloaded plugin: {}"`) to log `None`. Return the unloaded extension or capture it before deletion.
   - Outdated docstrings in `event_hooks_service.py` (claiming load paths skip label/dependency checks), `agent_profiles_service.py` (documenting a fixed `TypeError`), and `docs/framework-reference/framework-api-overview.md` (label typo `consortium.plugins.persistent_listeners` -> `consortium.plugins.persistent_listeners_plugin`).

---

## 8. Implementation Sequence (Phased PR Breakdown)

Execute as small, reviewable, independently testable phases so mechanical renames never obscure behavioral changes:

### Phase 0: Land Manifest Foundation
- Cherry-pick or merge commit `8ea55d10` (`ComponentManifestModel` + optional `type` validation + compatibility tests) onto the working branch.

### Phase 1: Mechanical Rename (`component` -> `extension`)
- Pure rename with **zero behavioral changes**:
  - Move directories and files listed in Section 6.1.
  - Rename classes, fields (`component_dependencies` -> `extension_dependencies`), services (`ComponentServices` -> `ExtensionServices`, `PathsService.extensions_directory`), exception hierarchies, error codes, `pyproject.toml` workspace members, `server_reloader.py`, `zensical.toml`, docs, and tests.
  - Update `AGENTS.md` repository layout section (`consortium/extensions/`).
  - Verify full test suite, `ruff`, `ty`, and pre-commit pass cleanly.

### Phase 2: Independent Lifecycle, C2 Type, and Resolver Fixes
Each item can land as its own small commit/PR:
1. **Persistence plugins and shutdown order:**
   - Migrate `persistent_listeners` and `persistent_agent_generators` to subscribe to `START_SERVER` (restore) and `STOP_SERVER` (snapshot) in `on_setup()` and unsubscribe in `on_teardown()`.
   - Update `Server._server_shutdown_procedure()` to run the target shutdown sequence (emit `STOP_SERVER` -> stop listeners and agent generators -> stop plugins -> tear down plugins and event hooks -> stop database).
2. **`C2TypesService` and profile registration fixes:**
   - Resolve string `agent_type` references and check duplicate `BaseAgentType` names during registration (never leaving a half-registered profile).
   - Compute compatible agent types dynamically on read (eliminating stale entries on unload).
   - Fix `AgentProfileLoaderService` / `ListenerProfileLoaderService` generic typing.
3. **Resolver, loader, and incidental bug fixes:**
   - Upfront duplicate-label detection, `set`-based invalid-dependency pruning, cycle isolation (skip cyclic subgraph + transitive dependents), `rglob("manifest.json")`, and subpackage eviction in `sys.modules` on reload.
   - Tighten label and dependency specifier validation (exact matching; reject extras, markers, and URLs).
   - Fix `auto_updater` (`paths_service`), `unload_*` return value/logging, and stale docstrings.
4. **Centralize registry wiring:**
   - Move plugin and event-hook loader/registry construction into `build_server_services()`.

### Phase 3: Unified `* -> *` Extension Loader (`ExtensionsService` + `ExtensionLabelIndex`)
1. Implement `ExtensionLabelIndex` with global `label -> extension` map, dependency edge tracking, single `asyncio.Lock`, and reserve-then-commit protocol.
2. Inject `ExtensionLabelIndex` into all four `ExtensionRegistryService` instances; update `_validate_registration()`, `load_extension()`, `register_extension()`, and `unload_extension_by_extension_id()` to use reserve-then-commit and enforce global label uniqueness, cross-kind dependency validation, and active-dependent unload refusal (`ExtensionHasDependentsError`).
3. Remove the autostart rollback in `PluginRegistryService` so a failed `start()` leaves the plugin registered in `INITIALIZED`/`FATAL` on both batch and single-plugin paths.
4. Implement `ExtensionsService` with:
   - `load_framework_extensions()` executing unified discovery, single `* -> *` topological sort, Stage 1 (register + `on_setup()`), and Stage 2 (autostart plugins in topological order), preserving HTTP-plugin startup failure propagation.
   - `shutdown_framework_extensions()` stopping plugins in reverse topological order and tearing down plugins and event hooks in reverse Stage 1 order.
5. Update `Server._server_startup_procedure()` to load repository metadata first, call `extensions_service.load_framework_extensions()`, call `app_service.freeze()`, and emit `START_SERVER`.
6. Update `Server._server_shutdown_procedure()` to delegate plugin/event-hook stop and teardown to `extensions_service.shutdown_framework_extensions()`.
7. Delete all 12 per-category `load_`/`unload_`/`reload_framework_*` methods and delete dead `ComponentDependencyNotRunningError` (now `ExtensionDependencyNotRunningError`) across all five exception modules.

### Phase 4: Documentation and Integration Verification
- Update framework docs to document:
  - Unified `* -> *` `extension_dependencies` with exact-label matching and PEP 508 specifier restrictions (no extras/markers/URLs).
  - Ready = registered (`on_setup` done), not `State.RUNNING`.
  - Extension lifecycle contract (`__init__` vs. `on_setup` vs. `on_started` vs. `START_SERVER`/`STOP_SERVER`).
  - Provider plugin convention (Terminal UI push-registration example) and hot-reload rules.
  - Fix the `persistent_listeners` label typo in docs.
- Note coordination with `feature/unified-cli`: once `feature/unified-cli` merges, align `consortium/cli/` (`component` -> `extension` commands, paths, and manifest helpers) with the new `consortium/extensions/` layout.

---

## 9. Acceptance Criteria

### A. Component-to-Extension Rename
- [ ] `consortium/components/` is moved to `consortium/extensions/` and `pyproject.toml` workspace members resolve cleanly via `uv sync --all-packages` and `server_extension_dependency_syncer.py`.
- [ ] All framework/server modules, classes, exceptions, error codes, `PathsService.extensions_directory`, `ExtensionServices`, and `extension_dependencies` use `extension` terminology with zero compatibility shims or deprecated aliases left behind.
- [ ] Non-extension occurrences of "component" (such as OpenAPI `components.schemas` and third-party `FastMCPComponent`) remain untouched.
- [ ] All existing unit and API tests pass after the rename phase with zero behavioral regressions.

### B. Unified Discovery and `* -> *` Dependency Graph
- [ ] All four extension kinds are discovered under `consortium/extensions/{listeners,agents,event_hooks,plugins}/` using `rglob("manifest.json")` and validated with `ExtensionManifestModel`.
- [ ] A manifest declaring an explicit `"type"` that mismatches its category directory fails validation with that domain's manifest schema error.
- [ ] Any extension kind can declare `extension_dependencies` on any other extension kind (including `listener -> plugin`, `agent -> plugin`, `agent -> agent`, `event-hook -> plugin`, `plugin -> event-hook`, `plugin -> listener`, `plugin -> plugin`) and is loaded in valid topological order.
- [ ] Duplicate labels within a batch (same kind or cross-kind) or colliding with already-loaded extensions are detected upfront and reported without silently dropping any extension.
- [ ] Dependency cycles skip only the cycle members and their transitive dependents, logging the cycle path while loading all non-cyclic extensions.
- [ ] Invalid dependencies (missing, incompatible version, or transitively invalid) skip only the affected extension and its transitive dependents.
- [ ] Exact label matching is enforced; labels with invalid identifier characters and dependency entries containing PEP 508 extras, markers, or URLs are rejected at metadata validation time.

### C. Shared Label Index, Locking, and Unload/Reload Invariants
- [ ] `ExtensionLabelIndex` enforces global label uniqueness and cross-kind dependency checks across all four registries under a single `asyncio.Lock`.
- [ ] Reserve-then-commit locking ensures two concurrent loads with the same ID or label across *different* registries cannot both succeed, while the lock is never held across `await on_setup()`, `await start()`, `await stop()`, or `await on_teardown()` (verified by a test where `on_setup()` triggers another extension load without deadlocking).
- [ ] Single-extension `load_*` and `register_*` methods on all four domain services validate against the global `ExtensionLabelIndex` and preserve domain-specific exception types.
- [ ] Attempting to unload or reload an extension that has one or more committed or in-flight-reserved dependents (of any kind) fails loudly with `ExtensionHasDependentsError` listing those dependents and leaves the extension loaded.
- [ ] Reloading a leaf extension with no dependents succeeds cleanly, evicting submodules under the extension directory from `sys.modules`, running `on_teardown()` on the old instance, and running `on_setup()` on the new instance.
- [ ] Dead `ExtensionDependencyNotRunningError` (formerly `ComponentDependencyNotRunningError`) and all 12 per-category `*_framework_*` batch methods are removed.

### D. 3-Stage Startup, Autostart Semantics, and Reverse Shutdown
- [ ] Repository metadata (`payloads`, `assets`, `artifacts`) loads before `extensions_service.load_framework_extensions()`.
- [ ] Stage 1 runs registration and `on_setup()` for all four kinds in `* -> *` topological order before Stage 2 starts any autostart plugin.
- [ ] A Stage 1 failure leaves the failing extension unregistered and prevents its dependents from registering.
- [ ] A Stage 2 autostart failure (and a single-plugin `load_plugin()` autostart failure) leaves the plugin registered in `INITIALIZED` or `FATAL` without rolling back or cascading into dependents.
- [ ] HTTP-contributing plugin failures in Stage 1 or Stage 2 propagate out of `load_framework_extensions()` to abort server startup before serving.
- [ ] `app_service.freeze()` executes after Stage 2 and before `START_SERVER` and `app_service.serve()`.
- [ ] `persistent_listeners` and `persistent_agent_generators` restore saved listeners/generators on `START_SERVER` (even for listener templates that depend on a plugin) and snapshot running state on `STOP_SERVER` with accurate `previously_running: true` values.
- [ ] Server shutdown runs strictly in order: `STOP_SERVER` -> stop listeners and agent generators -> stop plugins in reverse DAG order -> tear down plugins and event hooks in reverse Stage 1 order -> stop database.

### E. C2 Types and Incidental Bug Fixes
- [ ] An agent profile declaring a string `agent_type` resolves it during registration (requiring the defining profile in `extension_dependencies`); an unresolvable reference or duplicate `BaseAgentType` name never leaves a half-registered profile and never aborts loading unrelated extensions.
- [ ] Unloading an agent profile removes its contribution from compatible agent type queries (no stale entries remain on listener types).
- [ ] `auto_updater` accesses `self.services.paths_service` (no `AttributeError`).
- [ ] Unload log lines log the actual unloaded extension rather than `None`.

### F. Quality Gates
- [ ] `uv run ruff check consortium tests` passes with zero errors.
- [ ] `uv run ruff format --check consortium tests` passes.
- [ ] `uvx run ty check consortium` reports no new type errors (and resolves the profile loader generic mismatch).
- [ ] `uv run pytest --tb=short` passes in full, including new tests covering cross-kind dependency ordering, cycle isolation, duplicate cross-kind labels, reserve-then-commit concurrency, unload refusal with active dependents, Stage 2 non-rollback, persistence plugins on `START_SERVER`/`STOP_SERVER`, and reverse-order shutdown.
- [ ] `uv run pre-commit run --all-files` passes cleanly.
