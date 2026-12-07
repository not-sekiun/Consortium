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
- [ ] **`DELETE`** `tests/framework_tests/options_framework_tests/*.py` — Delete **464 lines of commented-out dead tests** referencing removed methods (`set_option_value`, `get_option_value`, `clear_option_value`) across all 5 files, then consolidate into 1 parametrized `test_options.py` (~670 lines saved total).
- [ ] **`DELETE`** `tests/client_tests/test_resource_management_commands.py:160-228` — `test_artifact_commands_execution` and `test_payload_commands_execution` have **zero assertions**.
- [ ] **`FIX` / `DELETE`** `tests/api_tests/test_user_accounts_api.py:32-100` — Fix no-op `client` runs: `test_create_user_account_with_duplicate_username` wraps body in `if client == admin_client:` while running 3× with full DB reset; `test_create_user_account` runs 6 non-admin 403s that each wipe/reset the DB.
- [ ] **`FIX` / `DELETE`** `tests/api_tests/test_assets_api.py:44-61, 129-141` — `test_upload_asset_requires_admin_or_operator` runs 2 no-op `client` branches; `test_get_asset_by_invalid_id_returns_404` has identical `if`/`else` branches.
- [ ] **`DELETE`** `tests/api_tests/common_json_response_schemas.py:127-141` — Dead unused legacy `ERROR_JSON_SCHEMA`.
- [ ] **`DELETE`** `tests/api_tests/conftest.py:30-42` — `validate_server_config_json_file_before_tests` asserts exact contents of local `data/server/server_config.json` even though tests run against an in-memory `ServerConfigModel`.
- [ ] **`DELETE`** `tests/api_tests/utils.py:151-153` — Unused `get_all_agent_generator_ids`.
- [ ] **`DELETE`** `tests/cli_tests/test_cli_browsers.py:887-897` — One-time migration guard `test_legacy_scripts_deleted_and_install_scripts_preserved`.
- [ ] **`DELETE`** Tombstone / negative-`hasattr` tests:
  - `tests/framework_tests/agents_framework_tests/test_payload_spooling.py:46-80` (hardcoded default ratios, `not hasattr(..., "MAX_PAYLOAD_SIZE")`, removed kwarg check)
  - `tests/framework_tests/agents_framework_tests/test_task_messages_queue.py:33-39, 297-306` (sentinel `is` check, `not hasattr(queue, "put_encoded")`)
  - `tests/services_tests/test_app_service.py:1254` (`not hasattr(server, "_app")`)
  - `tests/client_tests/test_client_config_loading.py:221` (`not hasattr(client_config_module, "CLIENT_RELEASE")`)
- [ ] **`DELETE`** Trivial `__str__`/`__repr__`/constant/class-hierarchy checks:
  - 14+ `test_str`/`test_repr` functions across `tests/services_tests/` (`test_plugins_service.py`, `test_event_hooks_service.py`, `test_listener_profiles_service.py`, `test_agent_profiles_service.py`, `test_connected_agents_service.py`, `test_assets_service.py`, `test_artifacts_service.py`, `test_payloads_service.py`, `test_c2_types_service.py`, `test_user_accounts_service.py`, `test_repository_service.py`, `test_authorization_service.py`, `test_database_service.py`, `test_app_service.py`)
  - `tests/cli_tests/test_cli_foundation.py:192-200, 479-488` (`test_main_exits_with_run_result`, `test_exit_codes_and_errors`)
  - `tests/server_tests/test_infrastructure_exceptions.py:17-46` (`__bases__` inspection)

---

## 4. `tests/api_tests/` Triage (~3,300–3,700 lines removable)

### Hand-Maintained JSON Schemas (~950 lines)
- [ ] **`DELETE` / `REWRITE`** `tests/api_tests/framework_components_json_response_schemas.py` (860 lines) & `common_json_response_schemas.py` (141 lines) — Replace hand-written dict schemas mirroring Pydantic response models (many with `"additionalProperties": False`) with real Pydantic `model_validate` / `TypeAdapter` checks in `utils.py::validate_response` + a compact `assert_error_response(response, status_code, error_code, detail=None)` helper.

### WebSocket Duplication (~800 lines)
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/api_tests/test_websocket_authentication_e2e.py` (325 lines) — 7 of 8 tests duplicate `test_events_api.py`. Fold 1 cold-start login→ticket→WS→event E2E test into `test_events_api.py` and delete this file.
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/api_tests/test_websocket_revocation_e2e.py` (265 lines) — All 5 tests duplicate `tests/services_tests/test_events_websocket_revocation.py` (L162–222 doesn't even hit HTTP; L256 globally patches `WebSocket.accept`). Keep 2 lean HTTP→WS smoke tests (account delete & logout) in `test_events_api.py` and delete this file.
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/api_tests/test_events_api.py` (846 lines) & `websocket_helpers.py` — Remove `outstanding_ticket_count()` inspecting private `_tickets`; replace `ws._from_app.empty()` with a public helper; delete unauthenticated 401 test (covered by `test_http_error_responses.py`), ticket-uniqueness test (covered in `test_websocket_tickets_service.py`), and direct service-redemption test (`L658-679`); parametrize role-connect, missing/unknown/empty ticket, malformed WS action, malformed JWT, and invalid subscribe/unsubscribe cases (~305 lines saved).

### Repetitive CRUD, 404/422, & RBAC Boilerplate (~1,550 lines)
- [ ] **`CONSOLIDATE`** Centralize ~46 standalone invalid-UUID (`422`) and unknown-UUID (`404`) test functions across 9 files (`test_agent_generators_api.py`, `test_listeners_api.py`, `test_assets_api.py`, `test_artifacts_api.py`, `test_payloads_api.py`, `test_agents_api.py`, `test_user_accounts_api.py`, `test_listener_templates_api.py`, `test_logout_api.py`) into one parametrized table in `test_http_error_responses.py` (~450 lines saved).
- [ ] **`CONSOLIDATE`** `test_assets_api.py` (416 L), `test_artifacts_api.py` (196 L), `test_payloads_api.py` (218 L) — Extract shared repository-resource CRUD/RBAC/immutable-`data` PATCH tests into one parametrized `test_repository_resources_api.py`; keep asset upload/archive/path-traversal tests in `test_assets_api.py`. Also replace `test_payloads_api.py:23` private `._repository_service.create_file` with public `create_payload_file` (~375 lines saved).
- [ ] **`CONSOLIDATE`** `test_listeners_api.py` (584 L), `test_agent_generators_api.py` (616 L), `test_listener_templates_api.py` (240 L), `test_agent_templates_api.py` (207 L) — Stop looping every lifecycle/error test across identical `mock_1` & `mock_2` (only endpoint re-derivation differs on listeners); condense the 3+3 copy-pasted update regression tests (`L247-367`, `L280-402`) into 1 each; parametrize shared template-creation tests (~375 lines saved).
- [ ] **`CONSOLIDATE` / `REWRITE`** `test_user_accounts_api.py` (820 lines) — Merge 4 overlapping update tests (`L163-290`); collapse 10 standalone 422/409 validation tests (`L429-569`) into 1 parametrized table; shrink `test_database_failures_are_hidden_by_api` (`L700-793`, currently patching 9 private `_user_accounts_database` methods) to 1–2 representative routes; evaluate dropping `test_update_own_user_account_returns_404_when_deleted_mid_request` (`L795-820`) (~425 lines saved).
- [ ] **`CONSOLIDATE`** `test_agents_api.py` (`L209-245` duplicate L44–91), `test_login_api.py` (`L15-54` overlap L75–94), `conftest.py` (factor shared `login_as` helper; dedupe client/listener fixtures), `test_tasks_api.py:258-259` (loosen exact `"deleted by an operator"` wording), `test_server_api.py:36-66` (reduce private `_server_config` patching) (~240 lines saved).

---

## 5. `tests/services_tests/` Triage (~3,300–4,000 lines removable)

### Shared `conftest.py` Infrastructure
- [ ] **`CONSOLIDATE`** Add shared helpers in `tests/services_tests/conftest.py`: (a) `make_app_service(...)` factory (currently copy-pasted in 7+ files), and (b) real/recording `EventsService` helper to replace `MagicMock(spec=EventsService)` + `patch("asyncio.create_task")` everywhere.

### Pure Mock-Wiring & Delegation Suites (~1,020–1,145 lines)
- [ ] **`DELETE` / `REWRITE`** `tests/services_tests/test_plugins_service.py` (461 L → cut ~280–310 L) — Delete `plugins_service_with_mock_registry` (`svc._plugin_registry_service = ...`), 12 pure delegation tests (`L140-336`), duplicate loader tests (`L100-134`), and self-mocked `test_load_framework_plugins_loads_from_directory` (`L343-359`); rewrite `reload_framework_plugins` (`L366-461`) without mutating `_plugins_directory` or mocking SUT methods; dedupe `test_load_plugin_validates_before_setup` vs `test_plugin_registry_service.py`.
- [ ] **`DELETE` / `REWRITE`** `tests/services_tests/test_event_hooks_service.py` (261 L → cut ~190–210 L) — Delete 13 mock-delegation / self-mocked tests (`L112-261`) and duplicate loader tests (`L72-107`); replace with 1–2 real contract tests using `_MOCK_EVENT_HOOKS` + real `EventsService`.
- [ ] **`DELETE` / `REWRITE`** `tests/services_tests/test_listener_profiles_service.py` (202 L) & `test_agent_profiles_service.py` (200 L) (cut ~260–290 L) — Both are 100% mocked and assert calls to private `mock_c2._resolve_*`. Replace with compact real-collaborator integration tests wiring real profile registries + `C2TypesService`.
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/services_tests/test_agent_file_manager_service.py` (189 L → cut ~110–125 L) — Delete 4 getter-delegation tests (`L40-77`); merge/parametrize 4 artifact-attribution tests (`L121-189`) without pinning all default kwargs; keep directory-read error + real file read.
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/services_tests/test_connected_agents_service.py` (364 L → cut ~180–210 L) — Delete direct private `_validate_agent_connected_to_listener` tests (`L71-89`); stop asserting all 18 default kwargs on `register_agent` (`L95-122`) and mock call sequences (`L260-286`); parametrize listener-scoping enforcement across scoped methods.

### Repository Wrapper Duplication & `asyncio.create_task` Patching (~650–750 lines)
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/services_tests/test_assets_service.py` (476 L), `test_artifacts_service.py` (368 L), `test_payloads_service.py` (379 L) — Replace ~38 `patch("asyncio.create_task")` patches with real/recording `EventsService` and assert actual `EventType` & payload (instead of `mock_task.called`); delete duplicated `RepositoryService` CRUD/move/copy/recovery tests; remove private `_reserved_resource_ids`/`_repository_metadata_file_path` assertions; keep each service's unique domain attribution/resolution/update contracts.

### Private Procedure, Internal State, & Optimization Coupling (~1,200–1,500 lines)
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_plugin_registry_service.py` (356 L → cut ~110–140 L), `test_event_hook_registry_service.py` (193 L → cut ~60–75 L), `test_component_registry_service.py` (274 L → cut ~45–60 L) — Rewrite tests off private `_component_load_procedure` / `_component_unload_procedure` / `_get_component_id` onto public `load_component` / `unload_component_by_component_id`; replace `asyncio.wait_for` monkeypatching with short real timeouts (`0.01s`); drop logger-call assertions; use real `EventsService`; delete duplicate `L129-133` in `test_component_registry_service.py`.
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_c2_types_service.py` (655 L) & `test_agent_type_references.py` (139 L) (cut ~260–320 L) — Rewrite 11 private `_resolve_*` tests (`L482-655`) via public profile loading; parametrize compatibility checks (`L361-474`); collapse 4 identical resolution-assertion tests (`L551-614`); remove private `_AgentTemplateMetadataModel` / `_assemble_component` calls and duplicate `L117-124`.
- [ ] **`REWRITE` / `DELETE`** `tests/services_tests/test_app_service.py` (1,294 L → cut ~180–240 L) — Keep strong HTTP/ASGI/auth/streaming/lifespan core; delete/rewrite internal call-order patching (`L986-1034`), `len(new_app.user_middleware) == 5` (`L782`), `_uvicorn_server` / `_server_config_service` mutations (`L763, 1070, 1136`), logger mocks (`L625-648`), `HTTPException.__mro__[1]` handler lookup (`L664`), mocked `_plugin_registry_service` (`L834-878`), and `_server_shutdown_procedure` private call (`L1139-1169`).
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/services_tests/test_user_accounts_service.py` (971 L → cut ~240–300 L) — Delete internal optimization test `test_unchanged_fields_skip_database_write` (`L828-852`); shrink `test_database_errors_are_wrapped` (`L663-752`) to inject a failing DB wrapper via constructor without locking in internal DB call choreography or exact message prose; merge 4 redundant unchanged-username no-op tests (`L299-374`) and duplicate `L279-296`; parametrize validation errors; loosen log wording at `L553`.
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_repository_recovery.py` (450 L), `test_repository_service.py` (708 L), `test_repository_objects.py` (442 L) (cut ~345–445 L) — Remove `_lock` assertions (`L76, 144-159, 206`), `_logger = MagicMock()` arg inspections, and `_reserved_resource_ids`/`_data_model` private access in `test_repository_recovery.py`; parametrize ~24 duplicated file vs. directory tests and remove duplicates in `test_repository_service.py` & `test_repository_objects.py`.
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/services_tests/test_component_manifest_compatibility.py` (369 L) & `test_component_loader_service.py` (434 L) (cut ~200–250 L) — Stop calling private `_validate_manifest_json_file`, `_load_component_manifest`, `_discover_components`, and checking `_ComponentSyncFailure` prose; eliminate the 143-case Pydantic Cartesian explosion (validate `ComponentManifestModel` once + 1 boundary test per loader/syncer); parametrize 11 loader error tests (`L114-230`).
- [ ] **`REWRITE` / `CONSOLIDATE`** Remaining service files (~200–275 L total):
  - `test_tasks_service.py` — Drop duplicate `L364-376`, merge `L169-182`; evaluate exposing or testing `_error_pending_tasks_for_agent` / `_register_task` via public boundaries.
  - `test_logging_service.py` — Delete `test_modify_sink_handler_id_changes_after_modify` (`L162-169`); merge granular `add_sink`/`configure_default_logging` tests; avoid inspecting `sink_kwargs` internals.
  - `test_consortium_mcp_plugin.py` — Delete private `_DeferredMCPApp._dispatch_api` test (`L31-70`, already covered E2E right below); run policy-independent MCP tool-schema checks once instead of 3×.
  - `test_events_websocket_revocation.py` — Replace `users_service._users[...] = user` with `users_service.create_user(...)`; clean up 5-tuple fixture unpacking.
  - `test_agents_service_check_in.py` — Rewrite off `mock_calls` order check (`mark_as_active < to_json`) and SUT self-mocking to assert the emitted `AGENT_CHECKED_IN` event payload.
  - `test_agent_generators_service.py` — Replace `_agent_generators` / `_agent_templates_service` private access with public lookup/constructor injection.
  - `test_websocket_tickets_service.py` — Delete duplicate `L69-75`; verify reaping via `MAX_OUTSTANDING_TICKETS = 1` instead of reading `service._tickets`.
  - `test_authorization_service.py` — Remove redundant local `anyio_backend` fixture (`L26-28`).
  - `test_server_utils.py` — Assert `list(tmp_path.iterdir()) == [path]` instead of hardcoded `.tmp` filename.

---

## 6. `tests/client_tests/` Triage (~3,500–4,200 lines removable; 37 → ~25 files)

### Shared `tests/client_tests/conftest.py` (~500–550 lines)
- [ ] **`CONSOLIDATE`** Create `tests/client_tests/conftest.py` with:
  - Session-scoped `anyio_backend` (removes 32 copies)
  - Shared `aiohttp` REST transport fake (dedupes 4 files)
  - Shared fake WebSocket control socket / `connection` fixture (dedupes 2 files + removes cross-file import at `test_transport_ownership.py:35`)
  - Shared `_Events` fake, `get_all_*` REST stub, `_make_context`, `alias_file`, and `Console` capture helper

### File Consolidations & Deletions
- [ ] **`DELETE`** `tests/client_tests/test_generator_interpreter_entry.py` (111 L) — Exact duplicate of `test_transport_ownership.py:586-637` (also delete that misplaced duplicate there if covered in `test_completion_interpreters.py`).
- [ ] **`CONSOLIDATE`** Merge `test_websocket_lifecycle.py` (281 L) into `test_client_websockets_events_api.py` (450 L) (~260 L saved) — Delete duplicate rollback test (`L349-375` vs `L233-258`) and `vars(events_api)` reflection test (`L135-146`); replace `api._event_handlers == {...}` assertions with behavioral event-frame dispatch checks.
- [ ] **`CONSOLIDATE`** Merge `test_command_registry.py` (183 L), `test_command_dispatch.py` (278 L), `test_argparse_actions.py` (79 L), `test_interpreter_contexts.py` (169 L) + trim `test_command_registration.py` (417 L) → 2 files (~420–450 L saved) — Remove duplicate alias/help/registration tests, private `._command_registry`/`._history`/`_register_agent_capability_commands` coupling, static export reflection (`L344-363`), and hardcoded disconnected command allow/denylists (`L365-381`).
- [ ] **`CONSOLIDATE` / `REWRITE`** Merge `test_session_disconnect.py` (289 L), `test_session_connect.py` (206 L), `test_session_info.py` (120 L), `test_rest_error_recovery.py` (234 L) → `test_session_commands.py` + `test_client_error_recovery.py` (~310–330 L saved) — Rewrite `test_session_connect.py` off private `_handle_connect_sub_command` onto public `command.run(context)`; rewrite `object.__new__(Client)` + `_connect.__wrapped__` + `_disconnect_all_sessions` onto public `Client.run()`; delete private `_completion_data_error` test (`L266-289`); drop duplicate `ClientConfig` schema matrix & exact `__notes__` prose.
- [ ] **`CONSOLIDATE`** Merge `test_load_json_config.py` (84 L, tests private `_load_json_config`) into `test_client_config_loading.py` (272 L) via public `load_aliases()` (~105 L saved); drop brittle `logger.add.call_args_list[0/1]` index checks.
- [ ] **`CONSOLIDATE`** Merge `test_interpreter_prompts.py` (117 L) into `test_prompt_reader.py` (197 L) (~115 L saved) — Keep XML-escaping regression test (`L43-95`); delete static prompt string test (`L97-117`) and mock-wired `PromptSession` kwargs / `echo.call_args_list[0/1/3]` checks.
- [ ] **`CONSOLIDATE`** Merge `test_generator_info.py` (225 L) into `test_template_and_update_commands.py` (769 L) (~230–260 L saved combined) — Delete duplicate Rich markup tests (`L186-225`, `L727-769`), `test_template_epilogs_differ_for_use_context` (argparse private), `__orig_bases__` reflection test (`L712-725`), and synthetic subclass inheritance test (`L683-710`).

### Command, UI, & Completion Cleanup
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/client_tests/test_resource_management_commands.py` (885 L → cut ~470 L) — Replace argparse `_subparsers._group_actions` inspection with `cmd.parse_arguments(...)`; delete zero-assertion smoke tests & English-article epilog test (`L706-718`); deduplicate download/decompression helpers & loosen prose assertions; drop zip-slip/traversal/symlink cases already exhaustively covered by `test_archive_utils.py`.
- [ ] **`CONSOLIDATE` / `LOOSEN`** `tests/client_tests/test_operator_and_server_commands.py` (838 L → cut ~300 L) — Delete static `.name`/`.autocompletes` mirroring (`L77-100`) and duplicate Rich markup test (`L282-298, L671-756`); parametrize REST forwarding and loosen exact prose assertions.
- [ ] **`REWRITE` / `LOOSEN`** `tests/client_tests/test_ui_and_formatter_utils.py` (436 L → cut ~210 L) — Remove hardcoded ANSI SGR byte checks (`\x1b[...`) and `object.__new__(InteractAgentInterpreter)` + private `_agent_task_completed_event_handler` (`L378-436`); keep plain-text escaping & no-`MarkupError` contracts.
- [ ] **`REWRITE` / `DELETE`** `tests/client_tests/test_client_rest_api.py` (625 L → cut ~245 L) — Call public endpoints instead of `api._make_api_request` / `api._session`; delete `time.perf_counter` / exact DEBUG log-format tests (`L419-506`), duplicate diamond-inheritance check (`L83-88`), and 12 thin URL-forwarding mock assertions (`L508-614`, keeping `update_own_user_account` validation); loosen exact exception string equality.
- [ ] **`REWRITE` / `CONSOLIDATE`** `tests/client_tests/test_transport_ownership.py` (637 L → cut ~220–255 L) — Delete duplicate generator-entry test (`L586-637`); merge duplicate disconnect test (`L247-273`); rewrite interpreter cleanup tests (`L451-531`) via public `interpreter.run()` instead of patching `_enter`/`_exit`/`_run_repl_loop`.
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/client_tests/test_completion_interpreters.py` (483 L) & `test_completion_store.py` (381 L) (cut ~260–300 L) — Delete duplicate agent-lifecycle & snapshot-retention tests (`L228-256`, `L290-308`); loosen exact `(subscribe, unsubscribe)` tuple-list assertion (`L348-357`) to REST cache-reuse; drive interpreters through public entry where possible.
- [ ] **`REWRITE` / `DELETE`** `tests/client_tests/test_agent_capability_command.py` (403 L → cut ~80–95 L) — Delete private `_generate_abbreviated_flags_from_option_name_list` unit test (`L100-112`); rewrite `test_command_instances_do_not_share_state` (`L266-293`) off internal dicts onto real parse/run isolation.
- [ ] **`CONSOLIDATE`** `test_task_list_command.py` (move REST query-param test `L252-295` to `test_client_rest_api.py`; loosen heading prose), `test_exec_command.py` (extract subprocess fixture), `test_alias_load.py` (share `alias_file` fixture).

---

## 7. `tests/framework_tests/` Triage (~2,100 lines removable)

- [ ] **`DELETE` / `REWRITE`** `tests/framework_tests/components_framework_tests/test_components.py` (1,647 L → cut ~495 L):
  - Delete tautological `_LEGAL_EDGES`/`_ILLEGAL_EDGES` matrix (`L48-59`), private `_transition_to_*` tests & `str`/`repr` tests (`L199-306`), `_PHASE_TO_OPERATION_MAP` import (`L16-18`), trivial `fatal_hook_error is None` (`L411-417`), `_force_state` `AssertionError` test (`L560-566`), `test_reset_clears_the_runtime_loop_task` (`L1107-1114`), trivial default-exception-set check (`L1484-1494`), and exact lifecycle duplicates (`L749-758`, `L870-877`, `L914-922`, `L988-995`, `L1587-1611`).
  - Rewrite `test_cancel_actually_cancels_the_runtime_loop_task` & `test_refused_stop_that_suspends_keeps_the_runtime_task_live` off private `_runtime_loop_task` onto observable hook/`wait_until_stopped()` contracts.
  - Parametrize `start` rejections, concurrent stop/cancel order, metadata negative tests (`L1305-1374`), and `Status.to_json()` (`L308-356`).
- [ ] **`CONSOLIDATE` / `REWRITE`** `tests/framework_tests/agents_framework_tests/test_agent_message_muxing.py` (917 L → cut ~300 L):
  - Delete whitebox monkeypatch test `test_sequential_muxer_does_not_scan_retained_terminal_records` (`L257-283`).
  - Parametrize basic muxer modes (`L95-358`) & 6 `submit_task` rejection tests (`L632-791`); extract shared agent/outbox factory to `conftest.py`; drop redundant `_task_runtime_service` checks where public muxer/task APIs already verify the contract.
- [ ] **`DELETE` / `REWRITE`** `tests/framework_tests/agents_framework_tests/test_task_messages_queue.py` (401 L → cut ~145 L):
  - Delete `sys.getsizeof` / `_MESSAGE_ENTRY_OVERHEAD` math tests (`L312-333`), `test_pydantic_and_orjson_encodings_are_byte_identical` (`L210-221`), `test_decode_never_uses_orjson_loads` (`L244-259`), sentinel & `hasattr` tests.
  - Rewrite >64-bit int round-trip (`L199-241`) via public `queue.put`/`queue.get`, and rewrite memory-accounting tests (`L337-367`) via observable queue backpressure (`queue.full()` / `TimeoutError`).
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/framework_tests/agents_framework_tests/test_payload_spooling.py` (397 L → cut ~170 L) — Delete constant-pinning/tombstone tests (`L46-80`) and subsumed read-back tests; parametrize spill-boundary & `max_size` checks across constructors without repeatedly asserting private `_resident_size`.
- [ ] **`REWRITE`** `tests/framework_tests/agents_framework_tests/test_task_handler_cancellation.py` (307 L → cut ~65 L) — Call public `agent.error_pending_tasks(...)` instead of private `_error_pending_tasks_for_agent`; verify inbox/outbox teardown behaviorally instead of inspecting `runtime.inbox`/`runtime.outbox`; share `_make_agent` in `conftest.py`; merge warning check (`L202-222`) into `L184-199`.
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/framework_tests/agents_framework_tests/test_task_runtime.py` (240 L → cut ~45 L) — Delete internal `AssertionError` guard (`L226-240`) and consolidate remaining 3 private `_try_transition_*` tests (`L198-224`).
- [ ] **`CONSOLIDATE`** `tests/framework_tests/options_framework_tests/` (5 files, 909 L → cut ~670 L) — Delete 464 commented lines + trivial `test_init_with_valid_params`, fix 2 broken `empty_choices` tests, merge into 1 parametrized `test_options.py`.
- [ ] **`CONSOLIDATE`** `tests/framework_tests/event_hooks_framework_tests/test_event_types.py` (188 L → cut ~85 L) — Delete 3 trivial/duplicate tests (`L51-54`, `L76-83`, `L128-133`); consolidate 9 micro-tests into 4 cohesive behavioral tests.
- [ ] **`CONSOLIDATE` / `REWRITE`** Root template tests (`test_per_instance_template_binding.py`, `test_template_default_isolation.py`, `test_template_validating_functions.py` — 286 L → cut ~90 L) — Merge into 1 `test_templates.py` with shared minimal template fixtures; rewrite validating-function tests to use real template subclasses instead of duck-typed stubs + unbound method calls.
- [ ] **`CONSOLIDATE`** `test_agent_communicator.py` (88 L, minor ~15 L trim) & `test_c2_types.py` (64 L, fix 2 broken tests + drop 2 trivial tests).

---

## 8. `tests/cli_tests/`, `database_tests/`, `server_tests/`, `fuzz_tests/` Triage (~1,400–1,770 lines removable)

### `tests/cli_tests/` (4,357 L → cut ~1,080–1,370 L)
- [ ] **`CONSOLIDATE`** Lazy-import & quiet-logging subprocesses (**13+ cold Python processes** across `test_cli_foundation.py:44-78, 407-447, 696-714`, `test_cli_browsers.py:899-939`, `test_component_commands.py:633-653`) → Consolidate into 2–3 focused subprocess tests in `test_cli_foundation.py` (also stop reading real workspace `data/server` at `L433`).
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
- [ ] **`DELETE` / `CONSOLIDATE`** `tests/server_tests/test_server_config.py` (316 L → cut ~60–90 L) — Delete `builtins.open` UTF-8 mock (`L129-138`, already proven by real UTF-8/non-UTF-8 file tests); decouple from Pydantic internal `type=...` codes; parametrize `missing_ok` & file/env/override precedence.
- [ ] **`REWRITE`** `tests/server_tests/test_start_server.py` (189 L → cut ~80–110 L) — Stop calling private `start_server._start_server` with 5–6 mocks and `"stop here"` exception hacks; test through `main`/CLI with real `tmp_path` config files and drop Loguru wording sink.
- [ ] **`DELETE`** `tests/server_tests/test_infrastructure_exceptions.py` (46 L) — Tautological `__bases__` & constructor check.
- [ ] **`KEEP`** `tests/database_tests/test_database_models.py` (75 L) & `tests/fuzz_tests/test_fuzz_api.py` (41 L) — Clean external contract tests; no changes needed.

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
