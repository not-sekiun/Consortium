# Final Design Spec: Decoupled Agent Handlers & Remote gRPC Generators

- **Status:** Stage 1 implemented on `feature/decouple-agent-handlers`, with the shared core handler deferred. Stage 2 is blocked, see 4.0.
- **Branch / Worktree:** `feature/remote-grpc-generators` (`.worktrees/remote-grpc-generators`)
- **Human-Readable HTML Version:** `design/remote-grpc-generators.html`
- **Execution Order:** Stage 1 (Decouple) → Stage 2a (Authless gRPC Generators) → Stage 2b (gRPC TLS/mTLS & Token Auth)

---

## 1. Canonical Glossary

Do not use `"worker"` in code, proto definitions, routes, or docs. Use these canonical terms:

- **`listener_type: str`**: Plain string naming a C2 transport protocol (e.g., `"http_consortium"`). Replaces `BaseListenerType`.
- **`agent_type: str`**: Plain string naming an implant command protocol (e.g., `"eula_multi"`). Replaces `BaseAgentType`.
- **Agent Handler (`BaseAgentHandler`)**: Server-side extension (`manifest.json` `"type": "agent-handler"`, default folder `consortium/extensions/handlers/`) mapping a unique `agent_type: str` to its `capabilities: set[type[BaseAgentCapability]]`.
- **Remote Provider**: An external process/VM connected outbound to Consortium over a single gRPC `ProviderControl.Connect` stream (umbrella term across Stage 2 generators and future remote listeners).
- **Remote Agent Template**: Reusable template registered by a Remote Provider (Mode A: `RegisterTemplate`). Operators create `0..N` generator instances from it.
- **Remote Agent Generator**: Runnable generator in `AgentGeneratorsService` backed by a Remote Provider—either created from a Remote Agent Template (Mode A) or registered directly (Mode B: `RegisterGenerator`).
- **Build (`build_id`)**: A single `start()` run of a `RemoteAgentGenerator`, bound to one pre-reserved `payload_id`.

---

## 2. Locked-In Architectural Decisions

1. **Decouple first, gRPC second:** Land Stage 1 (`BaseAgentHandler`, string `listener_type`/`agent_type`, `consortium_core` + selective capability subsetting) cleanly before implementing Stage 2 gRPC.
2. **Retire heavyweight type objects & `C2TypesService` cleanly (no shims):** Delete `BaseListenerType`, `BaseAgentType`, `ListenerTypeModel`, `AgentTypeModel`, `C2TypesService`, and `c2_types_service_exceptions.py`; move handler exceptions (`AgentHandlerNotFoundError`, `DuplicateAgentTypeNameError`) onto `AgentHandlersService` and update all callers/tests directly per `AGENTS.md`.
3. **One-way compatibility on `AgentTemplate`:** `BaseAgentHandler` stays 100% transport-agnostic (declares no listener compatibility) and `BaseListenerTemplate` declares only `listener_type: str`. `BaseAgentTemplate` (local and remote) is the sole source of truth for both `agent_type: str` and `compatible_listener_types: set[str]`. Reverse display metadata for `listener info` / `listener_template info` is computed directly via `AgentTemplatesService` (covering both local and remote templates) as `compatible_agent_templates` on `ListenerModel` / `ListenerTemplateModel`—which remains accurate even when multiple templates share `agent_type = "consortium_core"` over different transports.
4. **Selective core capabilities (deferred, see 4.0):**
   - Ship bundled `consortium/extensions/handlers/consortium/core/` (`agent_type = "consortium_core"`, 15 canonical Eula capabilities) exporting `CORE_CAPABILITIES` (and logical subgroup sets) for Python handler composition.
   - Support optional `supported_capabilities: set[str] | None = None` narrowing on `BaseAgentTemplate`, `PersistentPayloadDataModel`, remote `RegisterTemplate`/`RegisterGenerator`, and `RegistrationMessageModel`.
5. **Mode B (Direct Generator) implicit template:** Synthesize an implicit 1:1 `RemoteAgentTemplate` and **hide** it from `GET /api/agent-templates/all`, while keeping it resolvable by ID/label internally for `PayloadsService`, `AgentGeneratorModel`, and parameter updates.
6. **Mode B idle disconnect policy (smart auto-remove):**
   - If the generator never ran (`build_count == 0`): auto-remove from `AgentGeneratorsService` (`AGENT_GENERATOR_REMOVED`) and drop its hidden template.
   - If the generator ran `>= 1` build: retain it marked offline so operators keep its `event_log` and `build_steps` (`start()` raises `AgentGeneratorStartError`), and automatically rebind/replace it if the same `label` reconnects.
7. **Explicit `StopBuild` and `CancelBuild` in proto:**
   - `StopBuild(build_id)` → cooperative/refusable stop (`StopBuildAck(accepted, error_message)` maps to `generator.stop()` / `AgentGeneratorStopError`).
   - `CancelBuild(build_id)` → immediate non-refusable abort (maps to `generator.cancel()`).
8. **Authless-first gRPC rollout:** Stage 2a runs with `server.grpc.auth.mode = "none"` while defining and validating placeholder `ssl` and `auth` config fields in `GrpcConfigModel`. Stage 2b wires TLS/mTLS and bearer-token interceptor enforcement.
9. **Operator visibility:** Add read-only `GET /api/remote-providers` gated by `UserPermissions.READ_ALL_REMOTE_PROVIDERS`.
10. **Deferred (out of scope):** The shared `consortium_core` handler and `supported_capabilities`, Multi-entry `manifest.json` bundles (Option A packaging), Remote Listeners (Phase 2), and Remote Declarative `AgentHandler`s over gRPC.

---

## 3. Stage 1 Specification — Decouple `AgentHandler` & String C2 Types

### 3.1 Framework Primitives (`consortium/framework/`)

- **Add `consortium/framework/agents/base_agent_handler.py`:**
  - `BaseAgentHandler(ExtensionServicesMixin, ExtensionMetadata)`:
    - Required class attributes: `agent_type: str` (non-empty), `capabilities: set[type[BaseAgentCapability]] | None = None`.
    - `__init_subclass__`: sets `root_directory`, validates metadata + `agent_type` non-empty + no duplicate capability names, converts `capabilities` to `dict[str, type[BaseAgentCapability]]`, assigns `agent_handler_id = uuid.uuid4()`.
    - `to_json()` returns handler metadata + `agent_type` + serialized `capabilities`.
- **Remove:**
  - `consortium/framework/agents/base_agent_type.py` (`BaseAgentType`)
  - `consortium/framework/listeners/base_listener_type.py` (`BaseListenerType`)
- **Update `BaseListenerTemplate` (`consortium/framework/listeners/base_listener_template.py`):**
  - `listener_type: str` (non-empty string, validated in `_ListenerTemplateMetadataModel`).
  - `BaseListener.listener_type` property returns `str` (`self.creating_listener_template.listener_type`).
  - `to_json()` / `to_json_reference()` emit `"listener_type": self.listener_type` (`str`).
- **Update `BaseAgentTemplate` (`consortium/framework/agents/base_agent_template.py`):**
  - `agent_type: str` (non-empty string; remove `type[BaseAgentType] | str` union).
  - `supported_capabilities: set[str] | None = None` (optional subset of capability names from the target handler).
  - `BaseAgentGenerator.agent_type` returns `str`; `supported_capabilities` derived from creating template.
  - `to_json()` emits `"agent_type": self.agent_type` and `"supported_capabilities": sorted(self.supported_capabilities) if self.supported_capabilities is not None else None`.
- **Update `RegistrationMessageModel` (`consortium/framework/agents/agent_message_models.py`):**
  - Add `supported_capabilities: list[str] | None = None`.

### 3.2 Extension System & Services (`consortium/server/`)

- **Extension discovery & manifest:**
  - `consortium/server/models/extension_models.py`: `ExtensionType = Literal["plugin", "event-hook", "listener", "agent", "agent-handler"]`.
  - `consortium/server/services/extensions/extension_discovery.py`: add `"agent-handler": "handlers"` to `EXTENSION_DIRECTORIES`.
- **New `AgentHandlerKind` (`consortium/server/services/extensions/kinds/agent_handler_kind.py`):**
  - `manifest_type = "agent-handler"`, `entry_point_type = BaseAgentHandler`.
  - `on_register`: enforces uniqueness of `loaded.agent_type` across registered handlers (raises `DuplicateAgentTypeNameError` on collision).
  - Registered first in `ExtensionsService` kind priority order: `[agent_handler_kind, listener_profile_kind, agent_profile_kind, event_hook_kind, plugin_kind]`.
- **New `AgentHandlersService` (`consortium/server/services/agent_handlers_service.py`):**
  - View over `ExtensionRegistry` for `agent_handler_kind`:
    - `get_all_agent_handlers() -> list[BaseAgentHandler]`
    - `get_agent_handler_by_agent_type(agent_type: str) -> BaseAgentHandler` (raises `AgentTypeNotFoundError`)
    - `is_agent_type_registered(agent_type: str) -> bool`
- **Simplify `ListenerProfileKind` and `AgentProfileKind`:**
  - `ListenerProfileKind`: no longer instantiates `listener_type`; `ListenerProfile.listener_type` is `str`.
  - `AgentProfileKind`: remove `_resolve_agent_type_reference` and `_validate_agent_type_name_is_unique`. Validate on register that `supported_capabilities` (if not `None`) contains only valid capability names if the referenced handler is loaded (or validate against `AgentHandlersService` when present).
- **Retire `C2TypesService` (`consortium/server/services/c2_types_service.py` & `c2_types_service_exceptions.py`):**
  - Today `C2TypesService` only has two production callers (`BaseListenerType.registered_compatible_agent_types` and `Agent.__init__`). Once `BaseListenerType` is deleted and `Agent` resolves its handler via `AgentHandlersService`, `C2TypesService` has zero remaining production callers and is removed from `ServerServices` and `ExtensionServices`.
  - Delete `ListenerTypeNotFoundError` and `UnresolvableAgentTypeReferenceError`; move `AgentHandlerNotFoundError` (replacing `AgentTypeNotFoundError`) and `DuplicateAgentTypeNameError` into `consortium/server/exceptions/service_exceptions/agent_handlers_service_exceptions.py`.
- **Reverse compatibility discovery on `AgentTemplatesService`:**
  - Add `get_agent_templates_by_compatible_listener_type(listener_type: str) -> list[BaseAgentTemplate]` on `AgentTemplatesService` (scanning all visible local + Stage 2 remote templates where `listener_type in template.compatible_listener_types`).
  - Compatibility remains strictly one-way, declared on `BaseAgentTemplate` (UX/discovery metadata only; never enforced on agent check-in). `BaseAgentHandler` declares no listener compatibility.
  - `ListenerTemplate.to_json()` and `Listener.to_json()` expose `"compatible_agent_templates": [t.to_json_reference() for t in ...]` using `AgentTemplatesService` instead of `BaseListenerType.registered_compatible_agent_types`.
- **Update `PersistentPayloadDataModel` & `PayloadsService`:**
  - `consortium/server/models/repository_models.py`:
    ```python
    class PersistentPayloadDataModel(BaseModel):
        agent_template: PersistentAgentTemplateReferenceModel
        agent_type: str
        supported_capabilities: list[str] | None = None
        build_parameters: dict[str, JsonValue]
        payload_data: dict[str, JsonValue]
    ```
  - `PayloadsService._build_payload_resource_data()` stamps `agent_type=agent_template.agent_type` and `supported_capabilities` (sorted list or `None`).
  - `Payload` (`consortium/server/objects/payload_objects.py`) exposes `agent_type: str` and `supported_capabilities: list[str] | None` directly from `self._resource.data` (no dependency on template still being loaded!).
- **Update `Agent` (`consortium/server/objects/agent_objects.py`):**
  - Resolution order on `__init__`:
    1. Resolve `agent_type: str` (and optional payload `supported_capabilities`) from `payload_id` or `agent_type`.
    2. Look up `handler = agent_handlers_service.get_agent_handler_by_agent_type(agent_type=resolved_agent_type)`.
    3. Compute effective `self.capabilities: dict[str, type[BaseAgentCapability]]`:
       - Start with `dict(handler.capabilities)`.
       - If payload defines `supported_capabilities`, intersect keys with `set(payload.supported_capabilities)`.
       - If registration defines `supported_capabilities`, intersect keys with `set(registration_supported_capabilities)` (log warning for unknown names; never escalate outside handler).
  - `Agent.submit_task()` validates against `self.capabilities` and binds capability services using `handler._services`.
  - `Agent.to_json()` outputs `"agent_type": self.agent_type` (`str`) and `"capabilities": {name: cap.to_json() for name, cap in self.capabilities.items()}`.

### 3.3 Wire Models, Built-in Extensions, Client & Harness

- **Wire models (`consortium/api/models/`):**
  - Remove `ListenerTypeModel` and `AgentTypeModel` from `c2_type_models.py` (keep `AgentCapabilityModel`, `MitreAttackTechniqueModel`, `OpSecLevelModel`).
  - `ListenerTemplateModel.listener_type: str` + `compatible_agent_templates: list[LiveAgentTemplateReferenceModel]`; `ListenerModel.listener_type: str` + `compatible_agent_templates: list[LiveAgentTemplateReferenceModel]`; `ListenerReferenceModel.listener_type: str`.
  - `AgentTemplateModel.agent_type: str`, `AgentTemplateModel.supported_capabilities: list[str] | None`.
  - `AgentGeneratorModel.agent_type: str`, `AgentGeneratorModel.supported_capabilities: list[str] | None`.
  - `AgentModel.agent_type: str`, `AgentModel.capabilities: dict[str, AgentCapabilityModel]`.
- **Built-in extensions (`consortium/extensions/`):**
  - Create `consortium/extensions/handlers/consortium/core/`:
    - `manifest.json`: `{"entry_point": "handler:CoreAgentHandler", "enabled": true, "type": "agent-handler"}`
    - `handler.py`: `CoreAgentHandler(BaseAgentHandler)` with `label = "consortium.handlers.core"`, `agent_type = "consortium_core"`, `capabilities = CORE_CAPABILITIES`.
    - `agent_capabilities/`: move the 15 capabilities from `extensions/agents/consortium/eula/agent_capabilities/` here and export `CORE_CAPABILITIES`, `CORE_FILESYSTEM_CAPABILITIES`, `CORE_TRANSFER_CAPABILITIES`, `CORE_LIFECYCLE_CAPABILITIES`.
  - Update `consortium/extensions/agents/consortium/eula/python/agent_template.py` and `golang/agent_template.py` to set `agent_type = "consortium_core"` and remove `eula/agent_type.py`.
  - Update `consortium/extensions/listeners/consortium/http/listener_template.py` to set `listener_type = "http_consortium"` and remove `listener_type.py`.
- **Client & Harness:** Update references from `agent.agent_type.name` / `agent.agent_type.agent_capabilities`, `listener.listener_type.name`, and `listener.listener_type.registered_compatible_agent_types` to `agent.agent_type` / `agent.capabilities`, `listener.listener_type`, and `listener.compatible_agent_templates` (displaying template names/labels in `listener info` and `listener_template info`).

### 3.4 Stage 1 Acceptance Criteria

- [ ] `eula_python` builds payload, registers against `http_consortium`, checks in, and executes tasks end-to-end.
- [ ] `eula_golang` builds payload, registers against `http_consortium`, checks in, and executes tasks end-to-end.
- [ ] Unit + integration tests verify `BaseAgentHandler` registration, duplicate `agent_type` rejection, payload persistence of `agent_type` + `supported_capabilities`, template/registration subset intersection (and ignoring unknown implant-reported capability names).
- [ ] `uv run pytest --tb=short`, `uv run pytest tests/architecture_tests --tb=short`, and `uv run pre-commit run --all-files` pass.

---

## 4. Stage 2 Specification — Remote gRPC Generators

### 4.0 Blockers

Resolve these before starting Stage 2:

1. **Circular service dependency.** `AgentTemplatesService` needs `RemoteProvidersService` for remote templates, which needs `AgentGeneratorsService` for Mode B, which needs `AgentTemplatesService`. They cannot all be built through their constructors. Decide which service owns remote templates.
2. **Cancel cleanup is in the wrong hook.** `on_cancelled()` is skipped when the `cancel()` call is itself cancelled, so `CancelBuild` and the reservation release in 4.3 would sometimes not happen. Do both in `on_running()`, in a `finally`. Releasing a payload reservation also has no method today; add one or let reservations lapse.
3. **A provider restart kills Mode A generators.** Only Mode B rebinds on reconnect. Mode A generators stay tied to the template of the dead session and fail `start()` for good. Decide whether they rebind by template label.
4. **Validation cannot cross the wire.** Option and template validating functions are Python callables, so `OptionSpec` cannot carry them, and `StartBuild` has no way to refuse. Add an accept or refuse reply to `StartBuild` that maps to `AgentGeneratorStartError`.
5. **Authless mode has no guardrails.** Refuse `mode: none` on an address that is not loopback, and refuse `token` without TLS.

Suggested cuts:

- Mode B, unless there is a use case for it. It brings the hidden templates, the auto-remove rules and the rebinding with it.
- The placeholder `ssl` and `auth` settings in Stage 2a. Add them with the code that enforces them.
- The `grpclib` fallback. `grpcio` 1.86.1 has Python 3.14 wheels.

What Stage 1 did differently from section 3:

- The shared core handler (`consortium_core`) is deferred. The 15 capabilities moved to a handler for Eula instead, `consortium/extensions/handlers/consortium/eula/` (`consortium.handlers.eula`), and both Eula templates use its `agent_type = "eula_multi"`. Read `consortium_core` as `eula_multi` wherever it appears.
- `supported_capabilities` and the capability subgroup sets are not implemented. An agent with its own set of capabilities gets its own handler. Read past them wherever they appear in Stage 2.
- A template must list its handler in `extension_dependencies`, or it does not load.
- The Go acceptance test in 3.4 cannot pass as written: the Go agent registers, runs `ls` once locally and exits. It has no task loop.

### 4.1 Configuration & Packaging

- **Dependencies (`pyproject.toml`):** Add optional extra `grpc = ["grpcio>=...", "protobuf>=..."]`. First task of Stage 2a: verify prebuilt wheels for Python 3.14 on Windows/Linux/macOS (fallback contingency: `grpclib` with identical `.proto` contract). Fail startup cleanly if `server.grpc.enabled: true` without `grpc` installed.
- **Config (`consortium/server/models/server_models.py`):**
  ```python
  class GrpcSSLConfigModel(BaseModel):
      model_config = _CONFIG_SECTION
      keyfile: ProjectFilePath | None = None
      certfile: ProjectFilePath | None = None
      client_ca_file: ProjectFilePath | None = None


  class GrpcAuthConfigModel(BaseModel):
      model_config = _CONFIG_SECTION
      mode: Literal["none", "token", "mtls"] = "none"
      token: SecretStr | None = None


  class GrpcConfigModel(BaseModel):
      model_config = _CONFIG_SECTION
      enabled: bool = False
      local_host: str = "127.0.0.1"
      local_port: int = Field(default=50051, ge=1, le=65535)
      max_payload_bytes: int = Field(default=512 * 1024 * 1024, gt=0)
      heartbeat_timeout_seconds: float = Field(default=30.0, gt=0)
      ssl: GrpcSSLConfigModel = GrpcSSLConfigModel()
      auth: GrpcAuthConfigModel = GrpcAuthConfigModel()
  ```
  - Attach `grpc: GrpcConfigModel = GrpcConfigModel()` onto `ServerConfigModel`.
  - Stage 2a validates schema & dummy config fields; rejects `mode != "none"` with a clear not-yet-implemented config error until Stage 2b lands, or validates required fields (`token` for `"token"`, `keyfile`/`certfile`/`client_ca_file` for `"mtls"`).

### 4.2 Server Lifecycle (`consortium/server/server.py`)

- Preflight `_is_port_available()` checks both HTTP and (if enabled) gRPC host:port before startup.
- Startup order: DB → roles/accounts → repos → local extensions (`agent-handler` loads first!) → `app_service.freeze()` → start `grpc.aio.server()` and Uvicorn concurrently in `_serve()` on the same event loop → emit `START_SERVER`.
- Shutdown order: stop accepting new provider registrations → drain Uvicorn → emit `STOP_SERVER` → stop running listeners & generators (sending `StopBuild` / `CancelBuild` to active remote builds with grace timeout) → `await grpc_server.stop(grace=...)` → tear down extensions → close DB.

### 4.3 Core Domain & Proxy Classes

- **`RemoteProvidersService` (`consortium/server/services/remote_providers_service.py`):**
  - Core service on `ServerServices` (**NOT** exposed on `ExtensionServices`).
  - Owns connected `RemoteProviderSession` objects keyed by `session_id: uuid.UUID`.
  - Enforces label uniqueness across both `ExtensionRegistry` and active remote providers.
  - Validates `agent_type` via `AgentHandlersService.get_agent_handler_by_agent_type(agent_type)` and validates every entry in `supported_capabilities` (if non-empty) exists on that handler.
  - Exposes:
    - `get_all_providers() -> list[RemoteProviderSession]` (feeds `GET /api/remote-providers`).
    - `get_visible_agent_templates() -> list[RemoteAgentTemplate]` (Mode A only).
    - `get_agent_template_by_id(id)` / `get_agent_template_by_label(label)` (resolves both Mode A and hidden Mode B implicit templates for `PayloadsService` & `AgentGeneratorModel`).
    - Per-session build & upload authorization: verifies `(session_id, build_id, reserved_payload_id)` ownership before committing any step update, event log, or payload upload.
- **Runtime Proxy Objects (`consortium/server/remote/`):**
  - Do **not** abuse `BaseAgentTemplate.__init_subclass__` (which calls `resolve_extension_filepath`). Implement clean data-driven runtime classes sharing `RunnableLifeCycle`, `EventLogger`, and `consortium.framework.options`:
    - `RemoteAgentTemplate`: constructs real Consortium option objects (`SingleValueOption`, `ListValueOption`, `ChoiceValueOption`, `ToggleableChoicesValueOption`, `DictionaryValueOption`) from `OptionSpec` proto messages; keeps `create_agent_generator()` synchronous with local validation and default-filling; carries `hidden: bool = False`.
    - `RemoteAgentGenerator(RunnableLifeCycle)`:
      - `on_started()`: verifies provider session is connected; calls `agent_templates_payloads_service.reserve_payload_id()`; increments `build_count`; dispatches `StartBuild(build_id, generator_id, resource_label, reserved_payload_id, parameters)`.
      - `on_running()`: awaits build completion signal while incoming `BuildStepUpdate` and `EventLogMessage` events mutate `RemoteAgentGeneratorBuildStep` instances and `self.event_logger`.
      - `on_stopped()`: sends `StopBuild(build_id)` and awaits `StopBuildAck` (with timeout); raises `AgentGeneratorStopError` signal if `accepted=False`.
      - `on_cancelled()`: sends `CancelBuild(build_id)`, releases unused `payload_id` reservation, ignores late messages/uploads.
    - `RemoteAgentGeneratorBuildStep`: mirrors `BaseAgentGeneratorBuildStep.to_json()` (`name`, `description`, `datetime_started`, `datetime_stopped`, `time_elapsed_in_seconds`, `status`).
- **Mode B Smart Auto-Remove & Rebind:**
  - On `RegisterGenerator`: if a retained offline Mode B generator with the same `label` exists in `AgentGeneratorsService`, rebind it to the new session (updating options/steps/metadata) rather than duplicating; otherwise synthesize hidden `RemoteAgentTemplate` + create `RemoteAgentGenerator` and call `agent_generators_service.add_agent_generator(...)`.
  - On provider disconnect:
    - Any `RUNNING` build transitions to `ERRORED` (`AGENT_GENERATOR_RUNTIME_ERRORED`), discards upload spool, releases reservation.
    - Mode A templates are unregistered; existing idle Mode A generators remain inspectable and fail `start()` with `AgentGeneratorStartError("Remote provider is disconnected")`.
    - Mode B idle generators: if `build_count == 0`, call `agent_generators_service.remove_agent_generator_by_agent_generator_id(...)` and drop hidden template; if `build_count >= 1`, mark offline and keep for log inspection.

### 4.4 gRPC Transport (`consortium/server/grpc/` & `proto/`)

- **Proto file:** `proto/consortium/provider/v1/generator_provider.proto`
  - `ProviderControl.Connect(stream ProviderEvent) returns (stream ServerCommand)`:
    - `ProviderEvent`: `ProviderHello`, `RegisterTemplate`, `RegisterGenerator`, `UnregisterResource`, `StopBuildAck`, `BuildStepUpdate`, `EventLogMessage`, `BuildFinished`, `Heartbeat`.
    - `ServerCommand`: `Welcome`, `RegistrationResult`, `StartBuild`, `StopBuild`, `CancelBuild`, `HeartbeatAck`.
  - `GeneratorBridge.UploadPayload(stream UploadPayloadRequest) returns (UploadPayloadResponse)`:
    - First message must be `UploadPayloadHeader` (`session_id`, `build_id`, `payload_id`, `name`, `description`, `is_directory_archive`, `archive_format`, `sha256_hex`, `payload_data`).
    - Remaining messages are `bytes chunk`.
    - Server validates `(session_id, build_id, payload_id)` ownership first (`PERMISSION_DENIED` on mismatch), streams chunks into `tempfile.SpooledTemporaryFile(max_size=SPOOL_TO_DISK_ABOVE)` enforcing `server.grpc.max_payload_bytes` (`RESOURCE_EXHAUSTED` if exceeded), verifies optional `sha256_hex` (`DATA_LOSS` on mismatch), rewinds spool, and calls `agent_templates_payloads_service.create_payload_file(content=spool, payload_id=...)` or `create_payload_directory(content=spool, payload_id=...)`.

### 4.5 Operator REST Endpoint

- Add `consortium/server/api/remote_providers_api.py` + `consortium/api/models/remote_provider_models.py`:
  - `GET /api/remote-providers` (requires `UserPermissions.READ_ALL_REMOTE_PROVIDERS`): returns `list[RemoteProviderModel]` containing `session_id`, `provider_name`, `protocol_version`, `remote_address`, `datetime_connected`, `datetime_last_heartbeat`, `registered_templates`, `registered_generators`.

### 4.6 Stage 2 Acceptance Criteria

- **Stage 2a (Authless + Dummy Auth Config):**
  - [ ] `GrpcConfigModel` validates `server.grpc` settings (including placeholder `ssl` & `auth` fields) and disables gRPC cleanly when `enabled: false`.
  - [ ] End-to-end test with real gRPC client process covering Mode A (`RegisterTemplate` → operator `create` → `start` → step/log streaming → `UploadPayload` → payload downloadable & agent check-in resolves `eula_multi`).
  - [ ] End-to-end test covering Mode B (`RegisterGenerator` → hidden template absent from `/api/agent-templates/all` → immediate `start` → payload created → smart auto-remove verified for 0-build vs ≥1-build disconnect & rebind on reconnect).
  - [ ] Selective capability subsetting verified end-to-end from remote provider registration through agent check-in.
  - [ ] `StopBuild` (both accepted and refused → `AgentGeneratorStopError`) and `CancelBuild` verified.
  - [ ] Mid-build disconnect transitions generator to `ERRORED`, cleans up spool and reservation; unowned `UploadPayload` rejected with `PERMISSION_DENIED`; oversized upload rejected with `RESOURCE_EXHAUSTED`.
  - [ ] `GET /api/remote-providers` reflects live connected providers and removes them on disconnect.
- **Stage 2b (Auth Hardening):**
  - [ ] `auth.mode = "token"` rejects missing/invalid bearer tokens with `UNAUTHENTICATED`.
  - [ ] `auth.mode = "mtls"` enforces TLS + client certificate signed by `ssl.client_ca_file`.
  - [ ] All tests, `tests/architecture_tests`, and `pre-commit` pass.
