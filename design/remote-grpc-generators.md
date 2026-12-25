# Final Design Spec: Decoupled Agent Handlers & Remote gRPC Generators

- **Status:** Stage 1 implemented on `feature/decouple-agent-handlers`, with the shared core handler deferred. Stage 2a and 2b are implemented, see 4.7. Their design blockers are settled in 4.0.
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
- **Remote Agent Template**: Reusable template registered by a Remote Provider (`RegisterTemplate`). Operators create `0..N` generator instances from it.
- **Remote Agent Generator**: Runnable generator in `AgentGeneratorsService` backed by a Remote Provider, created by an operator from a Remote Agent Template.
- **Build (`build_id`)**: A single `start()` run of a `RemoteAgentGenerator`, bound to one pre-reserved `payload_id`.

---

## 2. Locked-In Architectural Decisions

1. **Decouple first, gRPC second:** Land Stage 1 (`BaseAgentHandler`, string `listener_type`/`agent_type`, `consortium_core` + selective capability subsetting) cleanly before implementing Stage 2 gRPC.
2. **Retire heavyweight type objects & `C2TypesService` cleanly (no shims):** Delete `BaseListenerType`, `BaseAgentType`, `ListenerTypeModel`, `AgentTypeModel`, `C2TypesService`, and `c2_types_service_exceptions.py`; move handler exceptions (`AgentHandlerNotFoundError`, `DuplicateAgentTypeNameError`) onto `AgentHandlersService` and update all callers/tests directly per `AGENTS.md`.
3. **One-way compatibility on `AgentTemplate`:** `BaseAgentHandler` stays 100% transport-agnostic (declares no listener compatibility) and `BaseListenerTemplate` declares only `listener_type: str`. `BaseAgentTemplate` (local and remote) is the sole source of truth for both `agent_type: str` and `compatible_listener_types: set[str]`. Reverse display metadata for `listener info` / `listener_template info` is computed directly via `AgentTemplatesService` (covering both local and remote templates) as `compatible_agent_templates` on `ListenerModel` / `ListenerTemplateModel`—which remains accurate even when multiple templates share `agent_type = "consortium_core"` over different transports.
4. **Selective core capabilities (deferred, see 4.0):**
   - Ship bundled `consortium/extensions/handlers/consortium/core/` (`agent_type = "consortium_core"`, 15 canonical Eula capabilities) exporting `CORE_CAPABILITIES` (and logical subgroup sets) for Python handler composition.
   - Support optional `supported_capabilities: set[str] | None = None` narrowing on `BaseAgentTemplate`, `PersistentPayloadDataModel`, remote `RegisterTemplate`, and `RegistrationMessageModel`.
5. **Templates only:** A Remote Provider registers templates, never generators. Registering a generator directly ("Mode B") was dropped, along with its hidden templates, auto-removal and rebinding. See `mode-b-notes.md`.
6. **Explicit `StopBuild` and `CancelBuild` in proto:**
   - `StopBuild(build_id)` → cooperative/refusable stop (`StopBuildAck(accepted, error_message)` maps to `generator.stop()` / `AgentGeneratorStopError`).
   - `CancelBuild(build_id)` → immediate non-refusable abort (maps to `generator.cancel()`).
7. **Authless-first gRPC rollout:** Stage 2a runs with `server.grpc.auth.mode = "none"` while defining and validating placeholder `ssl` and `auth` config fields in `GrpcConfigModel`. Stage 2b wires TLS/mTLS and bearer-token interceptor enforcement.
8. **Operator visibility:** Add read-only `GET /api/remote-providers/all` and `GET /api/remote-providers/{session_id}`, gated by `UserPermissions.READ_ALL_REMOTE_PROVIDERS` and `UserPermissions.READ_REMOTE_PROVIDER_BY_SESSION_ID`.
9. **Deferred (out of scope):** The shared `consortium_core` handler and `supported_capabilities`, Multi-entry `manifest.json` bundles (Option A packaging), Remote Listeners (Phase 2), and Remote Declarative `AgentHandler`s over gRPC.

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

### 4.0 Blockers, and how each is settled

Decided on 2026-12-25. The sections below follow them.

1. **`AgentTemplatesService` holds the remote templates**, next to the local ones. `RemoteProvidersService` depends on it, adds a template when a provider registers one, and removes it by ID when the session ends. A template keeps its session, so a generator reaches its provider through its template. No service that `RemoteProvidersService` depends on may depend on it, so there is no circular dependency.
2. **Build cleanup is in `on_running()`, in a `finally`**, because `on_cancelled()` is skipped when the `cancel()` call is itself cancelled. The cleanup closes the build and queues `CancelBuild`, unless the provider finished the build or accepted a stop. Commands go on the session's outgoing queue without waiting, so the cleanup cannot be interrupted. A payload ID that was reserved and not used is left to lapse: uploads for a closed build are refused, so nothing can claim it.
3. **Generators reconnect by template label.** `on_started()` looks up the current template with its label, makes it the generator's template, and checks the parameters against it. With no such template, or parameters it no longer accepts, `start()` fails with `AgentGeneratorStartError`. While the old session still holds the label, a new registration of it is refused, and the provider retries (at most until the heartbeat timeout).
4. **A provider can refuse a build.** It answers `StartBuild` with `StartBuildAck(build_id, accepted, error_message)`, and `on_started()` waits for it. A refusal, a timeout or a disconnect maps to `AgentGeneratorStartError`. If the start is refused, times out or is cancelled, `on_started()` closes the build itself, because `on_running()` never runs. The server still checks option types, required options and choices. The provider checks everything else, including whether it is busy.
5. **Without auth, only loopback is allowed.** The server does not start with `mode: none` on an address that is not loopback, or with `mode: token` without TLS. Until Stage 2b, a provider on another machine needs a tunnel, such as SSH.

Suggested cuts, not decided:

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
  - Refuses `mode: none` unless `local_host` is loopback (`localhost`, or an address `ipaddress` calls loopback), and `mode: token` without `keyfile` and `certfile`.
  - Stage 2a validates schema & dummy config fields; rejects `mode != "none"` with a clear not-yet-implemented config error until Stage 2b lands, or validates required fields (`token` for `"token"`, `keyfile`/`certfile`/`client_ca_file` for `"mtls"`).

### 4.2 Server Lifecycle (`consortium/server/server.py`)

- Before anything loads, `_can_serve()` checks the HTTP port and, if gRPC is enabled, that it is installed and its port is free.
- Startup order: DB → roles/accounts → repos → local extensions (`agent-handler` loads first!) → `app_service.freeze()` → start `grpc.aio.server()` → start Uvicorn on the same event loop → emit `START_SERVER`.
- Shutdown order: drain Uvicorn → emit `STOP_SERVER` → stop running listeners & generators, while providers are still connected to answer `StopBuild` → `await grpc_server.stop(grace=None)`, without a grace period because `Connect` streams do not end by themselves → tear down extensions → close DB.

### 4.3 Core Domain & Proxy Classes

- **`RemoteProvidersService` (`consortium/server/services/remote_providers_service.py`):**
  - Core service on `ServerServices` (**NOT** exposed on `ExtensionServices`).
  - Owns connected `RemoteProviderSession` objects keyed by `session_id: uuid.UUID`. Each session has its open builds and a queue of outgoing commands, which the task that owns the stream sends.
  - Adds templates to `AgentTemplatesService` and removes them when their session ends. Closes the session's open builds as failed when it disconnects.
  - Validates `agent_type` via `AgentHandlersService.get_agent_handler_by_agent_type(agent_type)` and validates every entry in `supported_capabilities` (if non-empty) exists on that handler.
  - Exposes:
    - `get_all_remote_provider_sessions() -> list[RemoteProviderSession]` (feeds `GET /api/remote-providers/all`).
    - `get_remote_provider_session_by_session_id(session_id) -> RemoteProviderSession` (feeds `GET /api/remote-providers/{session_id}`).
    - Per-session build & upload authorization: verifies `(session_id, build_id, reserved_payload_id)` ownership before committing any step update, event log, or payload upload.
- **`AgentTemplatesService`:** holds the remote templates and returns them from its existing getters. Add:
  - `add_remote_agent_template(agent_template)`: refuses a label that an extension or another remote template has.
  - `remove_remote_agent_template_by_agent_template_id(agent_template_id)`.
- **Runtime Proxy Objects (`consortium/server/remote/`):**
  - Do **not** abuse `BaseAgentTemplate.__init_subclass__` (which calls `resolve_extension_filepath`). Implement clean data-driven runtime classes sharing `RunnableLifeCycle`, `EventLogger`, and `consortium.framework.options`:
    - `RemoteAgentTemplate`: constructs real Consortium option objects (`SingleValueOption`, `ListValueOption`, `ChoiceValueOption`, `ToggleableChoicesValueOption`, `DictionaryValueOption`) from `OptionSpec` proto messages; keeps `create_agent_generator()` synchronous with local validation and default-filling.
    - `RemoteAgentGenerator(RunnableLifeCycle)`:
      - `on_started()`: looks up the current template by label and checks the parameters against it; calls `agent_templates_payloads_service.reserve_payload_id()`; sends `StartBuild(build_id, generator_id, resource_label, reserved_payload_id, parameters)`; awaits `StartBuildAck` (with timeout). Raises the `AgentGeneratorStartError` signal if there is no template, the parameters do not fit, or the build is refused or not answered. Closes the build if it does not return normally.
      - `on_running()`: awaits build completion signal while incoming `BuildStepUpdate` and `EventLogMessage` events mutate `RemoteAgentGeneratorBuildStep` instances and `self.event_logger`. Its `finally` closes the build and queues `CancelBuild`, unless the provider finished it or accepted a stop. Late messages and uploads for a closed build are ignored or refused.
      - `on_stopped()`: sends `StopBuild(build_id)` and awaits `StopBuildAck` (with timeout); raises `AgentGeneratorStopError` signal if `accepted=False`.
      - `on_cancelled()`: nothing to clean up, see 4.0.
    - `RemoteAgentGeneratorBuildStep`: mirrors `BaseAgentGeneratorBuildStep.to_json()` (`name`, `description`, `datetime_started`, `datetime_stopped`, `time_elapsed_in_seconds`, `status`).
- **On provider disconnect:**
  - Any `RUNNING` build transitions to `ERRORED` (`AGENT_GENERATOR_RUNTIME_ERRORED`), discards upload spool.
  - Its templates are unregistered; existing idle generators remain inspectable and fail `start()` with `AgentGeneratorStartError("Remote provider is disconnected")` until a provider registers a template with the same label.

### 4.4 gRPC Transport (`consortium/server/grpc/` & `proto/`)

- **Proto file:** `proto/consortium/provider/v1/generator_provider.proto`
  - `ProviderControl.Connect(stream ProviderEvent) returns (stream ServerCommand)`:
    - `ProviderEvent`: `ProviderHello`, `Heartbeat`, `RegisterTemplate`, `UnregisterTemplate`, `StartBuildAck`, `StopBuildAck`, `BuildStepUpdate`, `BuildLogEntry`, `BuildProgress`, `BuildFinished`.
    - `ServerCommand`: `Welcome`, `RegistrationResult`, `StartBuild`, `StopBuild`, `CancelBuild`.
  - `GeneratorBridge.UploadPayload(stream UploadPayloadRequest) returns (UploadPayloadResponse)`:
    - First message must be `UploadPayloadHeader` (`session_id`, `build_id`, `payload_id`, `name`, `description`, `archive_format` (set for a directory), `sha256_hex`, `payload_data`).
    - Remaining messages are `bytes chunk`.
    - Server validates `(session_id, build_id, payload_id)` ownership first (`PERMISSION_DENIED` on mismatch), streams chunks into `tempfile.SpooledTemporaryFile(max_size=SPOOL_TO_DISK_ABOVE)` enforcing `server.grpc.max_payload_bytes` (`RESOURCE_EXHAUSTED` if exceeded), verifies optional `sha256_hex` (`DATA_LOSS` on mismatch), rewinds spool, and calls `agent_templates_payloads_service.create_payload_file(content=spool, payload_id=...)` or `create_payload_directory(content=spool, payload_id=...)`.

### 4.5 Operator REST Endpoint

- Add `consortium/server/api/remote_providers_api.py` + `consortium/api/models/remote_provider_models.py`:
  - `GET /api/remote-providers/all` (requires `UserPermissions.READ_ALL_REMOTE_PROVIDERS`): returns `list[RemoteProviderSummaryModel]` containing `session_id`, `provider_name`, `remote_address`, `datetime_last_seen`.
  - `GET /api/remote-providers/{session_id}` (requires `UserPermissions.READ_REMOTE_PROVIDER_BY_SESSION_ID`): returns `RemoteProviderModel` containing `session_id`, `provider_name`, `protocol_version`, `remote_address`, `datetime_connected`, `datetime_last_seen`, `registered_agent_templates`, `registered_listener_templates`.

### 4.6 Stage 2 Acceptance Criteria

- **Stage 2a (Authless + Dummy Auth Config):**
  - [ ] `GrpcConfigModel` validates `server.grpc` settings (including placeholder `ssl` & `auth` fields) and disables gRPC cleanly when `enabled: false`. The server does not start with `mode: none` on an address that is not loopback.
  - [ ] End-to-end test with real gRPC client process (`RegisterTemplate` → operator `create` → `start` → step/log streaming → `UploadPayload` → payload downloadable & agent check-in resolves `eula_multi`).
  - [ ] Selective capability subsetting verified end-to-end from remote provider registration through agent check-in.
  - [ ] `StopBuild` (both accepted and refused → `AgentGeneratorStopError`) and `CancelBuild` verified, including a `cancel()` call that is itself cancelled.
  - [ ] `StartBuildAck` refusal, timeout and cancelled start verified: `start()` fails with the provider's message, and the generator can be started again.
  - [ ] After a provider restart, an existing generator builds again without being recreated, and fails to start if its parameters no longer fit the template.
  - [ ] Mid-build disconnect transitions generator to `ERRORED`, cleans up the spool; unowned `UploadPayload` rejected with `PERMISSION_DENIED`; oversized upload rejected with `RESOURCE_EXHAUSTED`.
  - [ ] `GET /api/remote-providers/all` reflects live connected providers and removes them on disconnect.
- **Stage 2b (Auth Hardening):**
  - [x] The server does not start with `auth.mode = "token"` without TLS.
  - [x] `auth.mode = "token"` rejects missing/invalid bearer tokens with `UNAUTHENTICATED`.
  - [x] `auth.mode = "mtls"` enforces TLS + client certificate signed by `ssl.client_ca_file`.
  - [ ] All tests, `tests/architecture_tests`, and `pre-commit` pass.

### 4.7 Progress and changes to this spec

Built, with tests: the `grpc` extra, the `.proto` file and its generated code, the `server.grpc` settings and their command line flags, starting and stopping gRPC with the server, `RemoteProvidersService`, and a gRPC server that handles hello, heartbeats, agent and listener templates, builds, payload uploads, remote listeners (`ListenerBridge`), and disconnects. Remote templates, generators and listeners work through `AgentTemplatesService`, `AgentGeneratorsService`, `ListenerTemplatesService` and `ListenersService`, as local ones do. `GET /api/remote-providers/all` lists the connected providers and `GET /api/remote-providers/{session_id}` returns one in full (with both `registered_agent_templates` and `registered_listener_templates`). The client shows them with `remote_provider list` and `remote_provider info`.

How remote generators differ from section 4.3, or add to it:

- A `RemoteBuild` holds one run: the answers of the provider, and how the build ended. The session has the open builds and the queue of commands.
- `on_started()` waits 10 seconds for `StartBuildAck`. `on_stopped()` has no limit of its own, because the services already limit a stop to 30 seconds.
- An accepted `StopBuildAck` that comes after `stop()` gave up ends the run as `ERRORED`, because nobody stopped it.
- Unregistering a template does not end its running builds.
- When a template changes after a reconnect, a generator can be updated to fit new options. If an option was removed, the generator has to be created again.
- An upload is refused once its build has ended, also halfway. It may pause for as long as the heartbeat timeout. An upload that failed can be tried again, and a second one gets `ALREADY_EXISTS`.
- The payload of a build cannot be stored once its template is unregistered, because a payload records its template.
- `max_payload_bytes` limits what is uploaded, not what an archive unpacks to.
- A report about an unknown build step, or a progress that is not from 0 to 100, becomes a warning in the generator's event log.

Known gaps:

- The persistence plugin restores generators when the server starts, before any provider has connected. It skips remote generators, and they are gone from its file after the next save.
- An extension that is loaded later can take the label of a remote template. The extension then wins, and generators of the remote template cannot start.

`proto/consortium/provider/v1/generator_provider.proto` replaces the messages listed in the HTML version. It differs from them:

- Option values and build parameters have their own types. `google.protobuf.Struct` turns every integer into a double.
- `compatible_framework_version` is on each template, as for local templates, and not on the hello.
- Left out: `supported_capabilities` (deferred in Stage 1), `max_concurrency` (a provider refuses a build when it is busy) and `HeartbeatAck` (nothing would use it).
- Any event counts as a heartbeat.

Stage 2b adds the `ssl` and `auth` settings of 4.1, with these rules:

- `mode: none` still only accepts a loopback address, also with TLS. `token` and `mtls` accept any address, and both need TLS.
- The modes do not combine: `mtls` does not check a token, and `token` does not ask for a client certificate.
- One token is shared by all providers. Neither mode ties the name in a provider's hello to who it is.
- The host whitelist and blacklist do not apply to gRPC.
