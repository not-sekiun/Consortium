# Test Suite Simplification & Triage Plan

- **Branch:** `refactor/test-suite-simplification` (branched off `feature/unified-cli` @ `aed33609`)
- **Baseline:** 124 `test_*.py` files (41,520 lines, 1,689 test functions) + 6 API test schema/helper files (~1,817 lines) ≈ **~43,337 lines** (vs. ~67,372 lines of production code)
- **Estimated Reduction:** **~13,600–15,800 lines (~32–37%)**, plus faster runs (removing 12–15 redundant cold Python subprocesses and dozens of wasted DB resets) and fixing **4 currently broken tests**

---

## 1. Testing Principles & Policy (Alpha Codebase)

Consortium is in **alpha**, so internal structures, helper modules, logging formats, CLI phrasing, and private implementation details change frequently. Tests exist to protect **external contracts and invariants**, not to freeze internal wiring.

### Core Rules for All New & Refactored Tests
1. **Test public contracts, not internals.**
   - Target stable boundaries:
     - **Service public contracts** (inputs, state transitions, emitted events, raised domain exceptions, persistence/rollback guarantees)
     - **Framework extension points** (`BaseAgentTemplate`, `BaseListenerTemplate`, `BasePlugin`, `BaseEventHook`, `BaseAgentCapability`, `Option` classes, lifecycle hooks, `Agent` communicator/task APIs)
     - **End-to-end REST & WebSocket API contracts** (HTTP status codes, response shapes via real Pydantic models, error codes, RBAC/auth/revocation, streaming/file security)
     - **Database public contracts** (real SQLite/SQLAlchemy CRUD, constraints, foreign keys, UTC datetime round-trips, transaction rollback, seeding idempotency)
     - **CLI & Client public contracts** (command execution via public entry points, exit codes, JSON envelopes, real filesystem/DB effects, completion/lexer/archive/redaction security)
2. **Do not reach overtly into internals unless a clear reason is documented.**
   - Avoid accessing or mutating private attributes/methods (`._*`), bypassing constructors via `object.__new__` / `__new__`, importing private classes/helpers, asserting mock call order/counts on internal collaborators, or monkeypatching internal helpers when a public path exists.
   - If an internal seam *must* be used (e.g., to deterministically trigger a race condition or verify GC/leak behavior that cannot be provoked publicly), leave a brief comment explaining **why** no public alternative is viable.
3. **Cover both positive and negative paths.**
   - Every public contract should verify meaningful happy paths (**positive**) and invalid inputs, permission denials, missing resources, error handling/rollback, and security/concurrency boundaries (**negative**).
4. **Stay minimal, efficient, and non-redundant.**
   - **Test each concern once at the right layer:** exhaustively test business/edge-case rules at the service/framework/DB layer, and keep API/CLI tests focused on wiring, auth, status/exit codes, serialization, and key E2E flows.
   - **Prefer real lightweight collaborators over mocks:** use in-memory SQLite, `tmp_path`, real/recording `EventsService`, and in-process ASGI transport instead of fragile mock choreography.
   - **Parametrize repetitive matrices & share fixtures in `conftest.py`:** eliminate copy-pasted CRUD/404/422 functions and duplicate fake transports.
   - **Avoid refactor traps:** do not assert exact human-facing error prose, `"Tip: ..."` strings, ANSI SGR escape bytes, exact Loguru wording/handler IDs, `time.perf_counter` formatting, Pydantic internal error `type=...` codes, or hand-maintained copies of Pydantic schemas.

### Triage Legend
- **Checkbox:** `[ ]` Pending triage/work · `[x]` Done · `[-]` Skipped / Won't Fix (add brief note)
- **Action tags:** `FIX` (broken test) · `DELETE` (dead/redundant/low-signal) · `CONSOLIDATE` (merge/parametrize/dedupe) · `REWRITE` (move off internals to public contract) · `LOOSEN` (drop brittle prose/ANSI/log assertions)

---

## 2. Suite Summary

| Suite | Files | Current Lines | Est. Reduction | % Cut |
|---|---:|---:|---:|---:|
| `tests/api_tests/` (+ schemas/helpers) | 19 (+6) | 8,088 | ~3,300–3,700 | 41–46% |
| `tests/client_tests/` | 37 | 11,591 | ~3,500–4,200 | 30–36% |
| `tests/services_tests/` | 37 | 12,347 | ~3,300–4,000 | 27–32% |
| `tests/framework_tests/` | 17 | 5,444 | ~2,100 | 39% |
| `tests/cli_tests/`, `database_tests/`, `server_tests/`, `fuzz_tests/` | 14 | 5,867 | ~1,400–1,770 | 24–30% |
| **Total** | **124 (+6)** | **~43,337** | **~13,600–15,800** | **32–37%** |

---

## 3. Quick Wins: Broken, Dead, & Zero-Signal Tests

Immediate, low-risk items (~1,200+ lines removed + 4 broken tests fixed):

- [x] **`FIX`** `tests/framework_tests/c2_types_framework_tests/test_c2_types.py:51-64` — `test_invalid_compatible_listener_types` and `test_invalid_compatible_agent_types` set `name = 123` (and referenced removed `compatible_*_types` attrs). Replaced with real `BaseAgentType` / `BaseListenerType` contract tests (valid capabilities indexing, wrong `name` type, empty `name`, invalid `agent_capabilities`, duplicate capability names).
- [x] **`FIX`** `tests/framework_tests/options_framework_tests/test_choice_value_option.py:19-25` & `test_toggleable_choices_value_option.py:18-24` — `test_init_with_empty_choices` passed `name=""`, so empty `available_values=set()` was never reached. Fixed `name="test_option"` in `ChoiceValueOption` and removed broken duplicate in `ToggleableChoicesValueOption`.
- [x] **`CONSOLIDATE`** `tests/framework_tests/options_framework_tests/*.py` — Consolidated all 5 files into 1 parametrized `test_options.py`.
- [x] **`DELETE`** `tests/client_tests/test_resource_management_commands.py:160-228` — `test_artifact_commands_execution` and `test_payload_commands_execution` had **zero assertions**.
- [x] **`FIX` / `DELETE`** `tests/api_tests/test_user_accounts_api.py:32-100` — Removed no-op `client` runs and unnecessary DB resets on duplicate-username and non-admin 403 tests.
- [x] **`FIX` / `DELETE`** `tests/api_tests/test_assets_api.py:44-61, 129-141` — Removed 2 no-op `client` branches in `test_upload_asset_requires_admin_or_operator` and collapsed identical `if`/`else` in `test_get_asset_by_invalid_id_returns_404`.
- [x] **`DELETE`** `tests/api_tests/common_json_response_schemas.py:127-141` — Dead unused legacy `ERROR_JSON_SCHEMA`.
- [x] **`DELETE`** `tests/api_tests/conftest.py:30-42` — `validate_server_config_json_file_before_tests` asserted exact contents of local `data/server/server_config.json` even though tests run against an in-memory `ServerConfigModel`.
- [x] **`DELETE`** `tests/api_tests/utils.py:151-153` — Unused `get_all_agent_generator_ids`.
- [x] **`DELETE`** `tests/cli_tests/test_cli_browsers.py:887-897` — One-time migration guard `test_legacy_scripts_deleted_and_install_scripts_preserved`.
- [x] **`DELETE`** Tombstone / negative-`hasattr` tests:
  - `tests/framework_tests/agents_framework_tests/test_payload_spooling.py:46-80` (hardcoded default ratios, `not hasattr(..., "MAX_PAYLOAD_SIZE")`, removed kwarg check)
  - `tests/framework_tests/agents_framework_tests/test_task_messages_queue.py:33-39, 210-221, 297-333` (sentinel `is` check, `orjson` vs Pydantic byte check, `not hasattr(queue, "put_encoded")`, CPython `sys.getsizeof` math)
  - *(Note: `test_app_service.py:1254` and `test_client_config_loading.py:221` remain tracked in their respective suite sections)*
- [x] **`DELETE`** Trivial `__str__`/`__repr__`/constant/class-hierarchy checks:
  - 12 trivial `test_str`/`test_repr`/`test_str_and_repr` suites across `tests/services_tests/`
  - `tests/cli_tests/test_cli_foundation.py:192-200, 479-488` (`test_main_exits_with_run_result`, `test_exit_codes_and_errors`)
  - `tests/server_tests/test_infrastructure_exceptions.py` (deleted file)

---

## 4. `tests/api_tests/` Triage (~3,300–3,700 lines removable)

### Hand-Maintained JSON Schemas (~950 lines)
- [x] **`DELETE` / `REWRITE`** `tests/api_tests/framework_components_json_response_schemas.py` (860 lines) & `common_json_response_schemas.py` (141 lines) — Replace hand-written dict schemas mirroring Pydantic response models (many with `"additionalProperties": False`) with real Pydantic `model_validate` / `TypeAdapter` checks in `utils.py::validate_response` + a compact `assert_error_response(response, status_code, error_code, detail=None)` helper. *(Done: both files deleted. `validate_response` takes `expected_model` (the route's own response model, e.g. `list[AgentModel]`) and fails on any body field the model does not declare, which keeps the old `additionalProperties: false` strictness; errors take `expected_error_code` and are checked against the shared `ErrorModel` envelope.)*

### WebSocket Duplication (~800 lines)
- [x] **`DELETE` / `CONSOLIDATE`** `tests/api_tests/test_websocket_authentication_e2e.py` (325 lines) — Folded cold-start login→ticket→WS→event E2E test into `test_events_api.py` and deleted file.
- [x] **`DELETE` / `CONSOLIDATE`** `tests/api_tests/test_websocket_revocation_e2e.py` (265 lines) — Folded 2 lean HTTP→WS revocation smoke tests (account delete & logout) into `test_events_api.py` and deleted file.
- [x] **`CONSOLIDATE` / `REWRITE`** `tests/api_tests/test_events_api.py` (846 L → 364 L) & `websocket_helpers.py` — Removed `outstanding_ticket_count()` inspecting private `_tickets`, replaced `ws._from_app.empty()` with `has_pending_messages()`, parametrized handshake/JWT/action/event validation cases. The permission test keeps its positive control (an admin ticket is still accepted while the spectator's permission is stripped).

### Repetitive CRUD, 404/422, & RBAC Boilerplate (~1,550 lines)
- [x] **`CONSOLIDATE`** Centralized standalone invalid-UUID (`422`) and unknown-UUID (`404`) tests across 9 API files into parametrized tables in `test_http_error_responses.py`.
- [x] **`CONSOLIDATE`** Consolidated shared repository-resource CRUD/RBAC/immutable-`data` PATCH tests across `assets`/`artifacts`/`payloads` into `test_repository_resources_api.py`; deleted `test_artifacts_api.py` & `test_payloads_api.py`; trimmed `test_assets_api.py` to asset-specific upload/archive/download tests; replaced private `._repository_service.create_file` with public `create_payload_file`. The immutable-`data` check forges every stored key plus an extra one, so it catches both replace and merge.
- [x] **`CONSOLIDATE`** `test_listeners_api.py` (584 L), `test_agent_generators_api.py` (616 L), `test_listener_templates_api.py` (240 L), `test_agent_templates_api.py` (207 L) — Stop looping every lifecycle/error test across identical `mock_1` & `mock_2` (only endpoint re-derivation differs on listeners); condense the 3+3 copy-pasted update regression tests (`L247-367`, `L280-402`) into 1 each; parametrize shared template-creation tests (~375 lines saved). *(Done: listener and generator rules run once on one mock_1 object per test, lifecycle permissions and 409 conflicts as parameter tables, and the three update regressions as one test each. `test_listener_templates_api.py` and `test_agent_templates_api.py` merged into `test_templates_api.py`, parametrized by kind. Unused `create_listeners_before_test`, `mock_listener_template_ids` and three `get_all_*_ids` helpers removed.)*
- [x] **`CONSOLIDATE` / `REWRITE`** `test_user_accounts_api.py` (820 lines) — Merge 4 overlapping update tests (`L163-290`); collapse 10 standalone 422/409 validation tests (`L429-569`) into 1 parametrized table; shrink `test_database_failures_are_hidden_by_api` (`L700-793`, currently patching 9 private `_user_accounts_database` methods) to 1–2 representative routes; evaluate dropping `test_update_own_user_account_returns_404_when_deleted_mid_request` (`L795-820`) (~425 lines saved). *(Done: edits by ID act on a fresh account fixture; one admin update test; non-admin 403s for every account route in one test; the 11 validation cases in one table that also checks a rejected request changes nothing; session revocation as parameter tables; the database-failure test cut to one 500 route and login, still patching the private database with a comment saying why; the mid-request-deletion test dropped, as it only worked by mocking the service under test.)*
- [x] **`CONSOLIDATE`** `test_agents_api.py` (`L209-245` duplicate L44–91), `test_login_api.py` (`L15-54` overlap L75–94), `conftest.py` (factor shared `login_as` helper; dedupe client/listener fixtures), `test_tasks_api.py:258-259` (loosen exact `"deleted by an operator"` wording), `test_server_api.py:36-66` (reduce private `_server_config` patching) (~240 lines saved). *(Done: agent name/description updates merged; login success folded into one per-role test and the two empty-401 failures parametrized; `login_as` in conftest backs the three session clients; the task-deletion check no longer matches message wording; server config redaction swaps in a `ServerConfigService` built with the test's database instead of patching `_server_config`.)*

---

## 5. `tests/services_tests/` Triage (~3,300–4,000 lines removable)

### Shared `conftest.py` Infrastructure
- [x] **`CONSOLIDATE`** Add shared helpers in `tests/services_tests/conftest.py`: (a) `make_app_service(...)` factory (currently copy-pasted in 7+ files), and (b) real/recording `EventsService` helper to replace `MagicMock(spec=EventsService)` + `patch("asyncio.create_task")` everywhere. *(Done: `make_app_service()` in the conftest replaces the nested `AppService` builds in the plugin, loader and manifest suites; `test_app_service.py`'s own helper, which also prepares the app, is renamed `prepared_app_service`. `RecordingEventsService` was already there.)*

### Pure Mock-Wiring & Delegation Suites (~1,020–1,145 lines)
- [x] **`DELETE` / `REWRITE`** `tests/services_tests/test_plugins_service.py` (461 L → cut ~280–310 L) — Delete `plugins_service_with_mock_registry` (`svc._plugin_registry_service = ...`), 12 pure delegation tests (`L140-336`), duplicate loader tests (`L100-134`), and self-mocked `test_load_framework_plugins_loads_from_directory` (`L343-359`); rewrite `reload_framework_plugins` (`L366-461`) without mutating `_plugins_directory` or mocking SUT methods; dedupe `test_load_plugin_validates_before_setup` vs `test_plugin_registry_service.py`. *(Done, 428 → 301 L: every test runs a real `PluginsService` over the mock plugins or plugins written into a temporary root; the reload tests use plugins that really fail to unload. Found a server bug, pinned by a strict xfail: `_component_unload_procedure`'s `_stop_plugin` swallows the `CancelledError` `asyncio.wait_for` uses for its timeout, so a plugin that never stops is unloaded without `force_unload`. The registry suite missed it because it patches `asyncio.wait_for`. The mocked registry copy of the validate-before-setup test goes with the registry item.)*
- [x] **`DELETE` / `REWRITE`** `tests/services_tests/test_event_hooks_service.py` (261 L → cut ~190–210 L) — Delete 13 mock-delegation / self-mocked tests (`L112-261`) and duplicate loader tests (`L72-107`); replace with 1–2 real contract tests using `_MOCK_EVENT_HOOKS` + real `EventsService`. *(Done: 261 → 154 L. A real `EventHooksService` on a real `EventsService`: discovery, framework load over the mock hooks, and a recording hook written into a temporary root that proves triggering by event type, unload and reload. The `component_directory` fixture for test-written components is shared in the services conftest.)*
- [x] **`DELETE` / `REWRITE`** `tests/services_tests/test_listener_profiles_service.py` (202 L) & `test_agent_profiles_service.py` (200 L) (cut ~260–290 L) — Both are 100% mocked and assert calls to private `mock_c2._resolve_*`. Replace with compact real-collaborator integration tests wiring real profile registries + `C2TypesService`. *(Done: both files (376 L) replaced by `test_c2_profiles_services.py` (~190 L): the two profile services on real loaders, registries and one `C2TypesService`, over copies of the API mock agent and listener in a temporary root. Covers compatibility indexing in either load order, reindexing on reload of either profile, and unload.)*
- [x] **`DELETE` / `CONSOLIDATE`** `tests/services_tests/test_agent_file_manager_service.py` (189 L → cut ~110–125 L) — Delete 4 getter-delegation tests (`L40-77`); merge/parametrize 4 artifact-attribution tests (`L121-189`) without pinning all default kwargs; keep directory-read error + real file read. *(Done: 189 → 119 L, on real assets and artifacts services over one repository: one parametrized attribution test across the four artifact creators, and one read test covering text, chunked binary and the directory error.)*
- [x] **`CONSOLIDATE` / `REWRITE`** `tests/services_tests/test_connected_agents_service.py` (364 L → cut ~180–210 L) — Delete direct private `_validate_agent_connected_to_listener` tests (`L71-89`); stop asserting all 18 default kwargs on `register_agent` (`L95-122`) and mock call sequences (`L260-286`); parametrize listener-scoping enforcement across scoped methods. *(Done: 364 → 171 L: one table of the seven agent-scoped methods, run once for an agent on this listener (forwarded) and once each for an agent on another listener or none (refused as not found, nothing forwarded); registration checks only the listener and the fields given.)*

### Repository Wrapper Duplication & `asyncio.create_task` Patching (~650–750 lines)
- [x] **`CONSOLIDATE` / `REWRITE`** `tests/services_tests/test_assets_service.py`, `test_artifacts_service.py`, `test_payloads_service.py` — Added `RecordingEventsService` to `tests/services_tests/conftest.py`, eliminated all ~38 `patch("asyncio.create_task")` patches, asserted actual `EventType` & payload emissions, removed duplicated `RepositoryService` tests and private `_reserved_resource_ids` checks, and converted `test_payloads_service.py` to native `anyio`. Service-specific create/add contracts across all three services (created event; failed placement emits nothing, keeps the source and the reservation) live in `test_repository_resource_services.py`.

### Private Procedure, Internal State, & Optimization Coupling (~1,200–1,500 lines)
- [x] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_plugin_registry_service.py` (356 L → cut ~110–140 L), `test_event_hook_registry_service.py` (193 L → cut ~60–75 L), `test_component_registry_service.py` (274 L → cut ~45–60 L) — Rewrite tests off private `_component_load_procedure` / `_component_unload_procedure` / `_get_component_id` onto public `load_component` / `unload_component_by_component_id`; replace `asyncio.wait_for` monkeypatching with short real timeouts (`0.01s`); drop logger-call assertions; use real `EventsService`; delete duplicate `L129-133` in `test_component_registry_service.py`. *(Done: 803 → 552 L across the three. Plugin registry: real plugins and a real `PluginLoaderService` through `load_component`/`unload_component_by_component_id`, with hooks that fail or hang for real instead of a patched `asyncio.wait_for`; one table covers a plugin that refuses, hangs or raises while stopping, and one whose cancel also fails. Event hook registry: real hooks on a real `EventsService`, checked by triggering events. Component registry: small real components and public methods only. Mutation-checked: the forced-cancel guard, autostart rollback and the register-before-setup order are each caught.)*
- [x] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_c2_types_service.py` (655 L) & `test_agent_type_references.py` (139 L) (cut ~260–320 L) — Rewrite 11 private `_resolve_*` tests (`L482-655`) via public profile loading; parametrize compatibility checks (`L361-474`); collapse 4 identical resolution-assertion tests (`L551-614`); remove private `_AgentTemplateMetadataModel` / `_assemble_component` calls and duplicate `L117-124`. *(Done: 775 → 150 L, plus ~80 L of resolution tests added to `test_c2_profiles_services.py`. The query tests run over one fixed set of registered profiles, table-driven; the private `_resolve_*` tests are replaced by real loading: a reference loaded before or after the profile it names resolves to the shared instance on profile and template, and an unresolvable reference, a duplicate type name or a non-class, non-string agent type is refused. `test_agent_type_references.py` is deleted: its private metadata-model and `_assemble_component` checks are covered by that loading.)*
- [x] **`REWRITE` / `DELETE`** `tests/services_tests/test_app_service.py` (1,294 L → cut ~180–240 L) — Keep strong HTTP/ASGI/auth/streaming/lifespan core; delete/rewrite internal call-order patching (`L986-1034`), `len(new_app.user_middleware) == 5` (`L782`), `_uvicorn_server` / `_server_config_service` mutations (`L763, 1070, 1136`), logger mocks (`L625-648`), `HTTPException.__mro__[1]` handler lookup (`L664`), mocked `_plugin_registry_service` (`L834-878`), and `_server_shutdown_procedure` private call (`L1139-1169`). *(Done: 1,294 → 1,166 L; the HTTP/ASGI/auth/streaming/lifespan core is untouched. Removed the logger mocks, the `__mro__` handler lookup (the empty login 401 is already checked over HTTP in the fallback test), the `_uvicorn_server` and middleware-count pins, and the `_server_config_service` mutation (the serve test builds its app service from the SSL config). The HTTP-owner tests register real plugins instead of patching `_plugin_registry_service`, which also folds in the registry-guard test. Deleted outright: `test_server_orders_preparation_and_always_shuts_down` (it replaced four private `Server` methods) and `test_stop_event_failure_does_not_prevent_component_cleanup` (it called `_server_shutdown_procedure` directly); the start/shutdown ordering now has no test, and a real one belongs with `tests/server_tests/test_start_server.py`.)*
- [x] **`DELETE` / `CONSOLIDATE`** `tests/services_tests/test_user_accounts_service.py` (971 L → cut ~240–300 L) — *(optimization test and duplicate `L279-296` deleted in `0b7aa7e6`/`6b4636c6`)* Delete internal optimization test `test_unchanged_fields_skip_database_write` (`L828-852`); shrink `test_database_errors_are_wrapped` (`L663-752`) to inject a failing DB wrapper via constructor without locking in internal DB call choreography or exact message prose; merge 4 redundant unchanged-username no-op tests (`L299-374`) and duplicate `L279-296`; parametrize validation errors; loosen log wording at `L553`. *(Done: 914 → 625 L. Create/find/delete is one lifecycle test plus tables for missing accounts, wrong credentials and invalid new accounts; updates are one table of payloads (unchanged-field no-ops and own-username resubmits included, each run twice) and one table of invalid updates that each assert nothing changed. The service is now built on a delegating database wrapper, so the failure, integrity, concurrent-delete and race tests replace wrapper methods instead of patching `service._user_accounts_database`; the database-failure test fails every database method rather than pinning which one each operation calls, and checks the error code and cause, not message prose. The password-logging check no longer matches log wording.)*
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_repository_recovery.py` (450 L), `test_repository_service.py` (708 L), `test_repository_objects.py` (442 L) (cut ~345–445 L) — Remove `_lock` assertions (`L76, 144-159, 206`), `_logger = MagicMock()` arg inspections, and `_reserved_resource_ids`/`_data_model` private access in `test_repository_recovery.py`; parametrize ~24 duplicated file vs. directory tests and remove duplicates in `test_repository_service.py` & `test_repository_objects.py`.
- [x] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_component_manifest_compatibility.py` (369 L → 205 L) — Eliminated the 143-case Pydantic Cartesian explosion (validate `ComponentManifestModel` once + boundary checks per loader/syncer) and deleted duplicate entry-point validation. *(Loader error-table parametrization in `test_component_loader_service.py` remains for later.)*
- [ ] **`REWRITE` / `CONSOLIDATE`** Remaining service files (~200–275 L total):
  - `test_tasks_service.py` — *(duplicate `L364-376` dropped in `0b7aa7e6`)* Drop duplicate `L364-376`, merge `L169-182`; evaluate exposing or testing `_error_pending_tasks_for_agent` / `_register_task` via public boundaries.
  - `test_logging_service.py` — *(handler-ID test deleted in `6b4636c6`)* Delete `test_modify_sink_handler_id_changes_after_modify` (`L162-169`); merge granular `add_sink`/`configure_default_logging` tests; avoid inspecting `sink_kwargs` internals.
  - [x] `test_consortium_mcp_plugin.py` — Deleted with the plugin's removal from the uv workspace (`4e85784a`): the plugin ships disabled and its `fastmcp` dependency stays out of the dev environment. `AppService` mounting/auth stays covered in `test_app_service.py`.
  - `test_events_websocket_revocation.py` — Replace `users_service._users[...] = user` with `users_service.create_user(...)`; clean up 5-tuple fixture unpacking.
  - `test_agents_service_check_in.py` — Rewrite off `mock_calls` order check (`mark_as_active < to_json`) and SUT self-mocking to assert the emitted `AGENT_CHECKED_IN` event payload.
  - `test_agent_generators_service.py` — Replace `_agent_generators` / `_agent_templates_service` private access with public lookup/constructor injection.
  - `test_websocket_tickets_service.py` — *(duplicate `L69-75` deleted in `0b7aa7e6`)* Delete duplicate `L69-75`; verify reaping via `MAX_OUTSTANDING_TICKETS = 1` instead of reading `service._tickets`.
  - [x] `test_authorization_service.py` — Remove redundant local `anyio_backend` fixture (`L26-28`).
  - `test_server_utils.py` — Assert `list(tmp_path.iterdir()) == [path]` instead of hardcoded `.tmp` filename.

---

## 6. `tests/client_tests/` Triage (~3,500–4,200 lines removable; 37 → ~25 files)

### Shared `tests/client_tests/conftest.py` (~500–550 lines)
- [x] **`CONSOLIDATE`** Populated `tests/client_tests/conftest.py` with:
  - [x] Session-scoped `anyio_backend` (32 duplicate copies removed)
  - [x] Shared `aiohttp` REST transport fake (`transport` / `rest_transport`)
  - [x] Shared `FakeControlSocket` + `connection` fixture (removed cross-file import at `test_transport_ownership.py:35`)
  - [x] Shared `make_rest_stub` helper

### File Consolidations & Deletions
- [x] **`CONSOLIDATE`** Merged `test_generator_interpreter_entry.py` into `test_completion_interpreters.py` (preserving `UseAgentTemplateInterpreter` no-listing check) and deleted file.
- [x] **`CONSOLIDATE`** Merged `test_websocket_lifecycle.py` into `test_client_websockets_events_api.py` (dropped duplicate rollback test & shared `connection` fixture) and deleted file. *(Rewriting remaining `api._event_handlers` dict checks to event-frame dispatch remains for Tier 7.)*
- [x] **`CONSOLIDATE`** Merged `test_argparse_actions.py` & `test_command_registry.py` into `test_command_dispatch.py` (dropped duplicate alias/help/arg-error tests) and deleted both files. *(`test_command_registration.py` rewritten to type at the real prompt; `test_interpreter_contexts.py` now runs each interpreter and checks the context its command receives, replacing `object.__new__(ClientSession)` and `_build_command_context`.)*
- [x] **`CONSOLIDATE` / `REWRITE`** `test_session_disconnect.py`, `test_session_connect.py`, `test_rest_error_recovery.py` — *(Merged `test_session_info.py` into `test_session_disconnect.py` and deleted `test_session_info.py`.)* Rewritten to run commands, interpreters and `Client.run()` against the in-memory server (`fake_server`, `client_sessions`, `typed_input` in the client conftest); only the teardown-failure stubs and the bottom-toolbar callback remain as documented seams.
- [x] **`CONSOLIDATE`** Merged `test_load_json_config.py` into `test_client_config_loading.py` via public `load_aliases()` and deleted file.
- [x] **`CONSOLIDATE`** Merged `test_interpreter_prompts.py` XML-escaping regression test into `test_prompt_reader.py` (dropped static prompt string test) and deleted file.
- [x] **`CONSOLIDATE`** Merged `test_generator_info.py` into `test_template_and_update_commands.py` (dropped duplicate Rich markup test) and deleted file.

### Command, UI, & Completion Cleanup
- [x] **`CONSOLIDATE` / `REWRITE`** `tests/client_tests/test_resource_management_commands.py` (885 L → cut ~470 L) — Replace argparse `_subparsers._group_actions` inspection with `cmd.parse_arguments(...)`; delete zero-assertion smoke tests & English-article epilog test (`L706-718`); deduplicate download/decompression helpers & loosen prose assertions; drop zip-slip/traversal/symlink cases already exhaustively covered by `test_archive_utils.py`. *(Done: asset, artifact and payload commands typed at a connected prompt against the in-memory server, downloads streamed from it; checks are on server requests, files written and warning/error markers, not prose. Traversal and symlink cases left to `test_archive_utils.py`; corrupt and zip-slip archives kept as one end-to-end cleanup check.)*
- [x] **`CONSOLIDATE` / `LOOSEN`** `tests/client_tests/test_operator_and_server_commands.py` (838 L → cut ~300 L) — Delete static `.name`/`.autocompletes` mirroring (`L77-100`) and duplicate Rich markup test (`L282-298, L671-756`); parametrize REST forwarding and loosen exact prose assertions. *(Done: commands typed at the home prompt against the in-memory server; Rich-markup literals folded into the ordinary display tests; credential sync checked by logging in again and reading what the server received.)*
- [x] **`REWRITE` / `LOOSEN`** `tests/client_tests/test_ui_and_formatter_utils.py` (436 L → cut ~210 L) — Remove hardcoded ANSI SGR byte checks (`\x1b[...`) and `object.__new__(InteractAgentInterpreter)` + private `_agent_task_completed_event_handler` (`L378-436`); keep plain-text escaping & no-`MarkupError` contracts. *(Done: a recording `terminal` fixture in the client conftest replaces ANSI byte checks; the task-completed test runs a live agent interpreter and pushes the event from the server.)*
- [x] **`REWRITE` / `DELETE`** `tests/client_tests/test_client_rest_api.py` (625 L → cut ~245 L) — Call public endpoints instead of `api._make_api_request` / `api._session`; delete `time.perf_counter` / exact DEBUG log-format tests (`L419-506`), duplicate diamond-inheritance check (`L83-88`), and 12 thin URL-forwarding mock assertions (`L508-614`, keeping `update_own_user_account` validation); loosen exact exception string equality. *(Done: every case drives public RestAPI methods against the in-memory server, including the task query-parameter test moved from `test_task_list_command.py`.)*
- [x] **`REWRITE` / `CONSOLIDATE`** `tests/client_tests/test_transport_ownership.py` (637 L → cut ~220–255 L) — Delete duplicate generator-entry test (`L586-637`); merge duplicate disconnect test (`L247-273`); rewrite interpreter cleanup tests (`L451-531`) via public `interpreter.run()` instead of patching `_enter`/`_exit`/`_run_repl_loop`. *(Done: REST, download, session-rollback and interpreter-cleanup cases all run against the in-memory server.)*
- [x] **`CONSOLIDATE` / `REWRITE`** `tests/client_tests/test_completion_interpreters.py` (483 L) & `test_completion_store.py` (381 L) (cut ~260–300 L) — *(`test_completion_interpreters.py` done: runs live interpreters via `running()`, asserts fetches and subscriptions as the server sees them. `test_completion_store.py` kept as the store's own contract suite over its public API; dropped the agent-lifecycle duplicate and the fake handler-dict checks in favour of a table asserting every event refreshes the completions it affects.)* Delete duplicate agent-lifecycle & snapshot-retention tests (`L228-256`, `L290-308`); loosen exact `(subscribe, unsubscribe)` tuple-list assertion (`L348-357`) to REST cache-reuse; drive interpreters through public entry where possible.
- [x] **`REWRITE` / `DELETE`** `tests/client_tests/test_agent_capability_command.py` (403 L → cut ~80–95 L) — Delete private `_generate_abbreviated_flags_from_option_name_list` unit test (`L100-112`); rewrite `test_command_instances_do_not_share_state` (`L266-293`) off internal dicts onto real parse/run isolation. *(Done: capabilities typed at a running agent interpreter; tasks checked as the server received them; instance isolation checked by two capabilities sharing option names.)*
- [x] **`CONSOLIDATE`** `test_task_list_command.py` (move REST query-param test `L252-295` to `test_client_rest_api.py`; loosen heading prose), `test_exec_command.py` (extract subprocess fixture), `test_alias_load.py` (share `alias_file` fixture). *(Done: `task list` typed against a server route that filters by the query it is sent; `alias_file` now a client conftest fixture used by five files; `test_exec_command.py` shares one fake-shell fixture.)*

- [x] **`REWRITE`** Remaining internal reaches in the client suite, outside the items above: `test_client_websockets_events_api.py` `api._event_handlers` (already noted for Tier 7); `test_custom_completer.py` replaces `completer._path_completer`; `test_prompt_reader.py` reads `reader._completer`, `_toolbar_callback`, `prompt_reader._prompt`; `test_command_dispatch.py` `object.__new__(ClientSession)` and `_build_command_context`; `test_client_config_loading.py` / `test_client_credential_redaction.py` call `_start_client` and read `client._repl_state`; `test_confirm_prompts.py` `object.__new__(ClientSession)` (file is on the keep list). *(Done: handler checks use `get_all_event_handlers()`; path completion runs against a `tmp_path` working directory; prompt checks read what the terminal is asked to show; dispatch and task-watch tests type at running interpreters on in-memory server sessions; client startup runs through `consortium client`. The tab-separated alias case was dropped: Tab completes at a real prompt, and `test_lexer.py` covers tabs.)*

---

## 7. `tests/framework_tests/` Triage (~2,100 lines removable)

- [ ] **`DELETE` / `REWRITE`** `tests/framework_tests/components_framework_tests/test_components.py` (1,647 L → cut ~495 L):
  - [x] Delete tautological `_LEGAL_EDGES`/`_ILLEGAL_EDGES` matrix (`L48-59`), private `_transition_to_*` tests & `str`/`repr` tests (`L199-306`).
  - [ ] Delete `_PHASE_TO_OPERATION_MAP` import (`L16-18`), trivial `fatal_hook_error is None` (`L411-417`), `_force_state` `AssertionError` test (`L560-566`), `test_reset_clears_the_runtime_loop_task` (`L1107-1114`), trivial default-exception-set check (`L1484-1494`), and exact lifecycle duplicates (`L749-758`, `L870-877`, `L914-922`, `L988-995`, `L1587-1611`).
  - [ ] Rewrite `test_cancel_actually_cancels_the_runtime_loop_task` & `test_refused_stop_that_suspends_keeps_the_runtime_task_live` off private `_runtime_loop_task` onto observable hook/`wait_until_stopped()` contracts.
  - [ ] Parametrize `start` rejections, concurrent stop/cancel order, metadata negative tests (`L1305-1374`), and `Status.to_json()` (`L308-356`).
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/framework_tests/agents_framework_tests/test_agent_message_muxing.py` (917 L → cut ~300 L):
  - [x] Delete whitebox monkeypatch test `test_sequential_muxer_does_not_scan_retained_terminal_records` (`L257-283`).
  - [ ] Parametrize basic muxer modes (`L95-358`) & 6 `submit_task` rejection tests (`L632-791`); extract shared agent/outbox factory to `conftest.py`; drop redundant `_task_runtime_service` checks where public muxer/task APIs already verify the contract.
- [ ] **`DELETE` / `REWRITE`** `tests/framework_tests/agents_framework_tests/test_task_messages_queue.py` (401 L → cut ~145 L):
  - Delete `sys.getsizeof` / `_MESSAGE_ENTRY_OVERHEAD` math tests (`L312-333`), `test_pydantic_and_orjson_encodings_are_byte_identical` (`L210-221`), `test_decode_never_uses_orjson_loads` (`L244-259`), sentinel & `hasattr` tests.
  - Rewrite >64-bit int round-trip (`L199-241`) via public `queue.put`/`queue.get`, and rewrite memory-accounting tests (`L337-367`) via observable queue backpressure (`queue.full()` / `TimeoutError`).
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/framework_tests/agents_framework_tests/test_payload_spooling.py` (397 L → cut ~170 L) — Delete constant-pinning/tombstone tests (`L46-80`) and subsumed read-back tests; parametrize spill-boundary & `max_size` checks across constructors without repeatedly asserting private `_resident_size`.
- [ ] **`REWRITE`** `tests/framework_tests/agents_framework_tests/test_task_handler_cancellation.py` (307 L → cut ~65 L) — Call public `agent.error_pending_tasks(...)` instead of private `_error_pending_tasks_for_agent`; verify inbox/outbox teardown behaviorally instead of inspecting `runtime.inbox`/`runtime.outbox`; share `_make_agent` in `conftest.py`; merge warning check (`L202-222`) into `L184-199`.
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/framework_tests/agents_framework_tests/test_task_runtime.py` (240 L → cut ~45 L) — Delete internal `AssertionError` guard (`L226-240`) and consolidate remaining 3 private `_try_transition_*` tests (`L198-224`).
- [x] **`CONSOLIDATE`** `tests/framework_tests/options_framework_tests/` — Consolidated 5 files into 1 parametrized `test_options.py`, and added the `validate_value` positive/negative contract for all 5 option classes plus `test_validating_functions.py` for the built-in validators (neither had any coverage before).
- [ ] **`CONSOLIDATE`** `tests/framework_tests/event_hooks_framework_tests/test_event_types.py` (188 L → cut ~85 L) — Delete 3 trivial/duplicate tests (`L51-54`, `L76-83`, `L128-133`); consolidate 9 micro-tests into 4 cohesive behavioral tests.
- [x] **`CONSOLIDATE` / `REWRITE`** Root template tests — Merged `test_per_instance_template_binding.py`, `test_template_default_isolation.py`, `test_template_validating_functions.py` into 1 `test_templates.py` using real template subclasses.
- [ ] **`CONSOLIDATE`** `test_agent_communicator.py` (88 L, minor ~15 L trim) & `test_c2_types.py` (64 L, fix 2 broken tests + drop 2 trivial tests).

---

## 8. `tests/cli_tests/`, `database_tests/`, `server_tests/`, `fuzz_tests/` Triage (~1,400–1,770 lines removable)

### `tests/cli_tests/` (4,357 L → cut ~1,080–1,370 L)
- [x] **`CONSOLIDATE`** Lazy-import & quiet-logging subprocesses consolidated from 13+ cold Python spawns into 2 focused tests in `test_cli_foundation.py` (using `tmp_path` instead of real workspace `data/server`).
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/cli_tests/test_cli_browsers.py` (939 L → cut ~320–400 L) — Delete legacy script check (`L887-897`), duplicate lazy-import (`L899-939`), private `repo_browser._actions` (`L438-448`), mocked exit duplicates (`L357-363`, `L724-737`), and duplicate uninitialized refresh (`L521-538`); replace `Mock(wraps=...)` spies with real filesystem assertions; cut 12-way matrix (`L564-639`) to 3–4 focused browser-wiring cases; drop exact `"Tip: ..."` / 10-header / widget-label tuple checks.
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/cli_tests/test_component_commands.py` (886 L → cut ~180–230 L) — Delete duplicate lazy-import (`L633-653`), `--help` check (`L70-77`), duplicate install-all (`L668-676`); fold invalid types into matrix; test manifest/name/source/dependency behavior through CLI boundary instead of internal `manifests.*` / `installation.*` / `scaffolding.*` helpers; parametrize git/HTTP acquisition & relax `timeout=60` / exact git flag slicing; loosen exact human text wording.
- [ ] **`DELETE` / `REWRITE`** `tests/cli_tests/test_repo_commands.py` (762 L → cut ~150–190 L) — Delete `test_service_builder_and_engine_disposal` (`L574-626`, private `._database_open` + spies, redundant with `test_cli_foundation.py`) and duplicate JSON-flag test (`L244-251`); fold export-selector & dry-run duplicates; stop asserting `mkdtemp(prefix=...)` (`L372-385`), patching private `_remove_path` (`L451-479`), or calling internal `plan_clear_repository` / `resolve_untracked_path` directly instead of CLI.
- [ ] **`DELETE` / `REWRITE`** `tests/cli_tests/test_account_commands.py` (721 L → cut ~160–200 L) — Delete misplaced `CLIContext` DB tests (`L108-149`, inspect `_database_open`); delete/rewrite private `account_browser._update` (`L691-711`) and `_choose_role` (`L478-481`); fold non-TTY test (`L547-552`) into `test_cli_browsers.py`; slim monolithic browser test (`L554-666`) by verifying external SQLite access between prompts instead of reading `_database_open`/`_server_services` and dropping 4 exact `"Tip: ..."` strings; loosen exact error prose.
- [ ] **`REWRITE` / `DELETE`** `tests/cli_tests/test_cli_foundation.py` (714 L → cut ~220–270 L) — Delete trivial/duplicate tests (`L80-88, 192-200, 258-274, 479-488`); move reloader (`L220-256`) to `server_tests/` and server-log format (`L449-477`) to `test_logging_service.py`; rewrite `CLIContext` (`L299-405`) and `--verbose` (`L649-694`) tests off argparse/`CLIContext` private attributes onto public `run(argv=...)` & `tmp_path` behavior.
- [ ] **`LOOSEN`** `tests/cli_tests/test_role_commands.py` (294 L → cut ~25–40 L) — Already very clean; just loosen exact prose & `LIVE_SERVER_NOTE` checks.
- [ ] **`DELETE`** `tests/cli_tests/test_server_config_loading.py` (41 L) — Pure mock delegation + `__suppress_context__`; replace with a ~15-line real-`tmp_path` test in `test_cli_foundation.py`.

### `tests/database_tests/`, `tests/server_tests/`, `tests/fuzz_tests/` (1,510 L → cut ~325–455 L)
- [ ] **`CONSOLIDATE` / `LOOSEN`** `tests/database_tests/test_user_accounts_database.py` (450 L → cut ~80–110 L) — Loosen exact constraint-error sentences; simplify 6-case `engine.sync_engine.dialect.do_commit` mock matrix (`L375-429`) to 1–2 representative rollback cases; consolidate fragmented getter tests (`L126-186`).
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/database_tests/test_engine.py` (393 L → cut ~70–100 L) — Rewrite `test_create_session_factory` (`L61-72`) to test post-commit attribute access behaviorally instead of inspecting `session_factory.kw`; drop Loguru warning sinks & `engine.pool.size() == 1`; parametrize fallback (`L75-188, 314-340`) & strict-mode (`L343-377`) tests; delete synthetic `DEFAULT_ROLES` / `AsyncEngine.dispose` whitebox test (`L291-312`).
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/server_tests/test_server_config.py` (316 L → cut ~60–90 L) — *(UTF-8 mock deleted in `0b7aa7e6`)* Delete `builtins.open` UTF-8 mock (`L129-138`, already proven by real UTF-8/non-UTF-8 file tests); decouple from Pydantic internal `type=...` codes; parametrize `missing_ok` & file/env/override precedence.
- [ ] **`REWRITE`** `tests/server_tests/test_start_server.py` (189 L → cut ~80–110 L) — Stop calling private `start_server._start_server` with 5–6 mocks and `"stop here"` exception hacks; test through `main`/CLI with real `tmp_path` config files and drop Loguru wording sink.
- [x] **`DELETE`** `tests/server_tests/test_infrastructure_exceptions.py` (46 L) — Tautological `__bases__` & constructor check.
- [ ] **`KEEP`** `tests/database_tests/test_database_models.py` (75 L) & `tests/fuzz_tests/test_fuzz_api.py` (41 L) — Clean external contract tests; no changes needed.

### Follow-ups Outside the Test Suite
- [ ] **Server startup rewrites tracked files.** `server_component_dependency_syncer` runs on every server start, overwrites `[tool.uv.workspace] members` in `pyproject.toml` with exactly the enabled components that have a `pyproject.toml`, and re-locks `uv.lock`. Anyone who runs the server from the repo gets a dirty working tree; that is how the `consortium_mcp` removal slipped into this branch's test diff. Hand edits to the member list are also undone silently, so a component's manifest `enabled` flag must agree with what is committed.

---

## 9. High-Value Contract Suites to Preserve (Reference Standard)

Use these as the pattern for new/refactored tests:
- **API:** `test_http_error_responses.py` (OpenAPI-driven 401/405 sweep), `test_roles_api.py`, `test_fuzz_api.py`, asset filename/path-traversal & session-revocation tests.
- **Services:** `test_users_service.py`, `test_authorization_service.py`, `test_events_service.py`, `test_events_websocket_revocation.py`, `test_database_service.py`, `test_websocket_tickets_service.py`, and the HTTP/ASGI core of `test_app_service.py`.
- **Framework:** Concurrency/race/cancellation tests in `test_components.py`, `test_agent_message_muxing.py`, `test_task_handler_cancellation.py`, `test_task_messages_queue.py`, and Windows handle-release/spooling tests in `test_payload_spooling.py`.
- **Client:** `test_lexer.py`, `test_option_conversion.py`, `test_archive_utils.py`, `test_resource_checksum.py`, `test_client_credential_redaction.py`, `test_custom_completer.py`, `test_completion_store.py`, `test_confirm_prompts.py`.
- **CLI & DB:** `test_role_commands.py`, `test_database_models.py`, archive traversal/link tests in `test_component_commands.py`, untracked path/symlink/junction matrices in `test_repo_commands.py`, and full CRUD E2E in `test_account_commands.py`.

---

## 10. Suggested Execution Phases

1. **Phase 1 — Quick Wins & Broken Test Fixes** (Section 3, ~1,200+ lines cut)
2. **Phase 2 — API Test Suite Streamlining** (Section 4, ~3,500 lines cut)
3. **Phase 3 — Services Test Suite Decoupling** (Section 5, ~3,500 lines cut)
4. **Phase 4 — Client Test Suite Consolidation** (Section 6, ~3,800 lines cut)
5. **Phase 5 — Framework, CLI, DB, & Server Cleanup** (Sections 7–8, ~2,800 lines cut)
