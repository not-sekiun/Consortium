# v0.1 Alpha: Durable Execution and Pre-Agentic Foundation

Status: Proposed implementation specification. Implementation has not started.

Release target: v0.1 alpha.

Primary priority: SQL-backed task records, followed by durable outcomes, task history, and explicit recovery semantics.

Related plans:

- [Native agentic foundation for v0.2](02_V0_2_NATIVE_AGENTIC_FOUNDATION_PLAN.md)
- [Agentic extension development](03_AGENTIC_EXTENSION_DEVELOPMENT_PLAN.md)
- [Existing CLI implementation plan](../CLI_IMPLEMENTATION_PLAN.md)

## 1. Purpose and release boundary

Make Consortium dependable for human operators and programmatic clients before introducing native AI controllers. An accepted task must have a durable record, its recorded result must remain retrievable after restart, and interruption must have an explicit meaning.

The release does not promise that remote work resumes after a server restart. Persisting a task is different from persisting its execution machinery or proving what happened remotely.

This plan is additive to the existing v0.1 MVP. It covers the execution prerequisites identified for the agentic roadmap; it is not an exhaustive inventory of unrelated alpha work.

### Required for this release

- SQL is authoritative for accepted task records and recorded terminal outcomes.
- Task lifecycle history and evidence references survive restart.
- Concurrent lifecycle updates have defined, transactional behavior.
- Submission, dispatch, interruption, deletion, and duplicate requests have explicit semantics.
- Operators and machine clients can retrieve authoritative task state and history.
- Existing flat RBAC and peer collaboration behavior remain intact.

### Deferred beyond this release

- Objective-level runs, planning, model integrations, and autonomous controllers.
- General workflow composition or a distributed workflow engine.
- Automatic recovery of arbitrary Python coroutines or remote sessions.
- Exactly-once remote execution guarantees.
- Persistence of every server-wide event or every system log entry.
- Multi-server active execution, unless independently required by the alpha.

## 2. Current implementation anchors

The following observations are from the reviewed framework and server code. Component implementations were not inspected.

| Area | Current anchor | Consequence |
|---|---|---|
| Task records | `consortium/server/services/tasks_service.py` stores tasks in a dictionary | Restart loses the authoritative task catalogue |
| Runtime machinery | `consortium/server/services/task_runtime_service.py` manages ephemeral handlers and queues | Keep runtime machinery separate from persisted records |
| Task model | `consortium/server/objects/task_objects.py` and `consortium/server/models/task_models.py` | Preserve recognizable task identity and API behavior while adding persistence |
| Event history | `consortium/framework/_core/event_logging/event_log.py` retains entries in memory | Task history requires durable storage and query support |
| Database scaffolding | `consortium/server/database/` and `consortium/server/server_database.py` | Existing SQL scaffolding needs consolidation and migrations; it is not an implemented task store |
| Result data | Capability outcomes carry messages and structured dictionaries | Persist outcomes explicitly instead of requiring clients to infer them from a transient log |
| Notifications | `consortium/server/services/events_service.py` dispatches concurrent handlers | Notifications cannot be the source of truth for recovery |

The existing CLI plan anticipates a separate SQL migration for resource repository metadata. Coordinate database composition and migrations with that work, without making task persistence wait for a complete repository rewrite.

## 3. Architectural rules

1. SQL owns durable task facts. An in-memory cache may accelerate reads but must not become a second authority.
2. Runtime queues, sockets, coroutine objects, and locks remain ephemeral.
3. Services own task behavior. API routes remain thin; database access does not spread into commands, listeners, or client interpreters.
4. Domain and API models should not require callers to manipulate ORM sessions or mapped entities.
5. Authorization remains at authenticated API boundaries through the existing RBAC model. Attribution fields are not ownership checks.
6. Resource caps, retention periods, and timeouts are explicit boundary policy. Optional mechanism parameters default to off or unbounded unless an existing public contract requires otherwise.
7. Start with the supported deployment topology. Do not introduce distributed coordination solely to anticipate later releases.

## 4. Work packages

### A1. Establish one database lifecycle and migration path

Priority: P0. This starts the implementation sequence.

Requirements:

- Select and document the initially supported SQL backend and connection configuration.
- Consolidate overlapping engine and database initialization helpers into one composition path.
- Define transaction and connection lifetimes appropriate to the server's asynchronous execution model. Blocking database work must not unintentionally stall unrelated requests.
- Introduce versioned schema migrations. Table creation helpers are not a substitute for an upgrade strategy.
- Detect missing, older, and newer schema revisions at startup and produce actionable errors.
- Make migration execution an explicit administrative operation; do not silently modify a populated deployment on normal server startup.
- Define backup and restore expectations for the selected backend.
- Add any dependencies through `uv add`, using the appropriate dependency group.

Acceptance criteria:

- A clean database can be initialized reproducibly.
- A database at the preceding supported revision can be upgraded without losing task data.
- An incompatible schema prevents the server from accepting work.
- Configuration and diagnostics do not expose connection credentials.

Decision to resolve before implementation: which backend is supported for the alpha. Supporting several engines is not a prerequisite; the selected engine's transaction and concurrency behavior must be verified.

### A2. Make task records SQL-backed

Priority: P0. Depends on A1.

Minimum logical record:

| Field group | Required contents |
|---|---|
| Identity | Stable task ID and record revision |
| Target attribution | Original agent ID plus a minimal name/type snapshot for historical display |
| Invocation | Command, resolved arguments, and applicable capability identity/version information |
| Actor attribution | Initiating actor reference and display snapshot, with a distinct value for trusted internal submissions |
| Lifecycle | State, creation/start/completion timestamps, and interruption or error details |
| Outcome | Reference to the canonical recorded result |
| Contract | A schema/version marker sufficient to interpret historical records |

Requirements:

- Preserve task IDs when loading historical records. Reconstruction must not invoke submission or create a new UUID.
- Record resolved arguments so defaults changing later do not change the historical meaning of a task.
- Query SQL directly for filtered history; do not load every task into memory at startup.
- Retain history when an agent deregisters, is deleted, or no longer exists after restart.
- Avoid foreign-key cascades from transient agent/session records that would erase task history.
- Preserve attribution when an operator is renamed or deleted. Historical role snapshots must never authorize current operations.
- Define serialization of custom option values and reject unsupported persisted values before accepting work.

Acceptance criteria:

- Restart leaves existing task IDs, invocation data, timestamps, and states available.
- Historical task retrieval works when its original live agent is absent.
- Existing service callers can use supported task operations without depending on ORM internals.
- Task listing does not require all historical records to reside in RAM.

### A3. Persist outcomes and task event history

Priority: P0. Depends on A2.

Requirements:

- Store a canonical terminal result containing outcome category, message, structured data, error details, and evidence references.
- Distinguish a capability-reported failure from an infrastructure exception or an interrupted/unknown outcome.
- Store task progress and output events with a stable task-local sequence and timestamp.
- Commit the terminal task transition, canonical result, and required terminal history entry atomically.
- Keep large binary content in the resource repository and persist references instead of embedding it in task rows.
- Avoid duplicate canonical outcomes merely because the same result is delivered repeatedly.
- Preserve existing capability event logging behavior while defining how task-associated entries reach durable storage.
- Do not require all component, plugin, or system logs to become SQL-backed in this package.

Acceptance criteria:

- A recorded result and its required history survive restart together.
- Clients can retrieve a canonical outcome without parsing free-text logs.
- Event pagination remains stable while additional entries are appended.
- A database failure during terminal persistence cannot leave a task claiming success without its result.

### A4. Define transactional lifecycle and race handling

Priority: P0. Depends on A2 and A3.

Specify legal transitions and implement conditional updates or an equivalent transaction-safe mechanism.

| Situation | Required behavior |
|---|---|
| Two terminal results race | One canonical transition wins; duplicates or conflicting observations remain diagnosable |
| Completion races with agent deletion | A task has one defined terminal outcome and retained history |
| A late result follows interruption | Apply a documented reconciliation rule; never silently overwrite history |
| A caller deletes active work | Follow explicit existing or revised deletion rules; deletion must not imply cancellation |
| A task result has already committed | Retrying the persistence path does not create another terminal outcome |
| A live process cannot write SQL | Do not report an uncommitted state change as durably recorded |

Keep execution state separate from delivery certainty. A server-side handler entering `RUNNING` does not necessarily prove that a remote command started.

Acceptance criteria:

- Every persisted state can be explained by a permitted transition or explicit recovery transition.
- Concurrent writers cannot produce contradictory canonical results.
- Transaction rollback leaves an interpretable previous state.

### A5. Make acceptance and dispatch consistent

Priority: P0. Depends on A2 and A4.

Requirements:

- Define task acceptance as a successful database commit, not creation of an in-memory object.
- Persist sufficient submission intent before execution may begin.
- Separate preparation/validation from the point at which work becomes executable.
- Use a transactional dispatch-intent record or equivalent recoverable mechanism for the gap between commit and runtime submission.
- Define what can be retried safely and what must be marked uncertain.
- Reject new work clearly when durable acceptance is unavailable.
- Publish notifications only after their underlying facts commit. A notification failure must not roll back already accepted work or cause duplicate submission.

Recovery matrix:

| Failure point | Required interpretation |
|---|---|
| Before acceptance commits | Task was not accepted; runtime execution must not start |
| After acceptance, before dispatch begins | Durable pending work exists; recovery applies the documented eligibility rules |
| During dispatch with no reliable acknowledgement | Delivery may be uncertain; do not blindly execute again |
| After a result arrives, before result commit | Outcome may be lost to the server; preserve uncertainty or recover from a supported acknowledgement protocol |
| After result commit, before client notification | Result is retrievable; reconnecting clients recover it from SQL |

Transport implementations may offer stronger acknowledgement guarantees, but core must not invent them. Transport changes require a separate review of the relevant components.

### A6. Define startup and disconnection recovery

Priority: P0. Depends on A4 and A5.

Requirements:

- Identify records belonging to a previous server execution that still appear active.
- Reconcile them before exposing a misleading healthy execution state.
- Distinguish known pending submission, known terminal work, and uncertain execution.
- Define whether uncertainty is represented by a new state or separate lifecycle metadata. Make this a deliberate API compatibility decision.
- Do not recreate sessions, queues, or handlers merely by deserializing a task.
- Preserve unknown tasks until a supported reconciliation procedure or explicit operator action resolves them.
- Make recovery repeatable if the server crashes during recovery itself.

Acceptance criteria:

- Restart does not leave permanently misleading running records.
- Recovery does not automatically repeat work whose effects are unknown.
- A recovered record states why it was interrupted or why its outcome is uncertain.

### A7. Offer explicit request idempotency

Priority: P0 for submission reliability. Depends on A2 and A5.

Requirements:

- Accept an optional submission idempotency key at the API boundary.
- Persist its operation namespace, actor identity context, canonical request fingerprint, and resulting task ID.
- Repeating a compatible request returns the original accepted task. Reusing a key for different parameters produces a defined conflict.
- Reauthorize every request before returning data. A matching key is not a credential.
- Make concurrent use of the same key converge through a database constraint or equivalent atomic mechanism.
- Define behavior after task deletion and for optional idempotency-record retention. Do not silently reuse a key while its previous meaning is still retained.

Actor context here prevents accidental request collisions and preserves attribution; it must not add task ownership restrictions.

### A8. Stabilize machine-facing task and capability contracts

Priority: P1. Depends on persisted task/result semantics.

Requirements:

- Expose consistent task detail, canonical outcome, history, and evidence retrieval operations.
- Provide explicit filtering and deterministic pagination, including tie-breaking where timestamps match.
- Preserve structured error codes and document compatibility-impacting state changes.
- Make omission, partial output, final output, and no-result behavior distinguishable.
- Standardize capability descriptions, argument metadata, platform compatibility, and declared prerequisites.
- Provide a compatible way for capabilities to declare versioned output schemas. Existing capabilities can remain untyped, but the interface must identify that fact.
- Continue authoritative argument validation at execution submission; machine-readable metadata is descriptive, not a replacement for validation.
- Keep the REPL as a client of these contracts. Automation must not depend on terminal rendering or quiet-time heuristics.

Required alpha floor: stable retrieval and outcome semantics, plus an output-contract mechanism. A complete conversion of every existing component to rich schemas is deferred and requires authorization to inspect those components.

### A9. Recover client state from durable history

Priority: P1. Depends on A3 and A8.

Requirements:

- Document live events as notifications rather than a durable message queue.
- Support reconnect by reading current task state and task history after a known sequence.
- Allow clients to deduplicate overlapping live and historical entries.
- Ensure state can be recovered even if a notification was missed entirely.
- Define a query/subscription reconciliation procedure that does not lose updates between the initial snapshot and live subscription.
- Preserve the peer operator model: every appropriately authorized operator can inspect shared work and subscribe to the existing shared events.

A globally replayable server event stream is not required for this release.

### A10. Preserve evidence and operational integrity

Priority: P1. Depends on A3 and the repository services.

Requirements:

- Define how artifact creation and task-result linkage recover if one succeeds and the other fails.
- Keep database metadata and file content consistency explicit; SQL and filesystem writes are not one atomic transaction.
- Detect dangling references and unreferenced staged files through an administrative reconciliation mechanism.
- Define deletion behavior for evidence referenced by retained tasks. At minimum, preserve enough metadata to distinguish intentionally removed evidence from a missing file.
- Specify backup/restore ordering for SQL and referenced resources.
- Keep raw task evidence distinct from redacted display/export representations. Avoid copying secrets into general logs or diagnostic messages.
- Make retention and cleanup explicit administrator policy. No hidden task-history expiry is introduced.

The resource metadata SQL migration may share this infrastructure, but changing its storage format is not required to achieve task durability if the current repository interface can satisfy these guarantees.

## 5. Implementation sequence

| Milestone | Packages | Completion gate |
|---|---|---|
| M1: Database foundation | A1 | Supported backend, composition, and migrations are defined |
| M2: Durable task history | A2, A3 | Recorded tasks, outcomes, and history survive restart |
| M3: Reliable execution boundary | A4, A5, A6, A7 | Acceptance, races, duplicate requests, and recovery have verified semantics |
| M4: Client and evidence contracts | A8, A9, A10 | Human and machine clients recover state and evidence consistently |
| M5: Alpha readiness | Cross-cutting validation | Release criteria below are satisfied |

Do not begin native controller integration while M2 and M3 remain unresolved. A demonstration that depends on volatile state would obscure the foundation work rather than validate it.

## 6. Validation specification

These are implementation acceptance requirements, not instructions to run tests during planning. Repository rules require explicit authorization before executing tests or linting.

- Fresh initialization, supported migration, incompatible revision, and restore scenarios.
- Task creation/readback after process restart and after deletion of the original agent.
- Transaction rollback for partial result writes.
- Concurrent completion, duplicate results, deletion, and late-result reconciliation.
- Failure injection at each acceptance/dispatch/result boundary in A5.
- Idempotency-key collision, changed parameters, concurrent requests, and revoked sessions.
- Historical pagination while entries are appended.
- Reconnect with missed and duplicated notifications.
- Artifact staging failure, missing evidence, and interrupted cleanup.
- Queries against a representative retained task volume, without loading all records into memory.

## 7. Release acceptance checklist

- [ ] SQL is authoritative for accepted task records.
- [ ] Outcomes and required task history are durable.
- [ ] Supported migrations and backup/restore expectations are documented.
- [ ] Accepted work cannot silently disappear at the commit/dispatch boundary.
- [ ] Unknown execution outcomes remain explicit and are not blindly retried.
- [ ] Concurrent lifecycle changes produce one canonical interpretation.
- [ ] Optional request idempotency behaves consistently.
- [ ] Historical task retrieval does not depend on a live agent or session.
- [ ] Clients can recover task state without parsing terminal output or receiving every event.
- [ ] Evidence references, deletion, retention, and reconciliation have defined behavior.
- [ ] RBAC, revocation, and attribution preserve the existing authorization model.
- [ ] No model service is required to use the framework.

## 8. Decisions to record before implementation

| Decision | Recommended direction | Resolve by |
|---|---|---|
| Initial SQL backend | Support one backend well before claiming portability | M1 |
| Persistence integration | A focused task repository and transaction boundary, not a universal object persistence framework | M1 |
| Migration execution | Explicit administrative upgrade with startup compatibility checks | M1 |
| Unknown outcome representation | Publicly distinguish uncertainty without overloading success/failure | M2 |
| Task history ordering | Stable per-task sequence independent of wall-clock timestamps | M2 |
| Restart dispatch policy | Reconcile first; resubmit only when eligibility and delivery certainty justify it | M3 |
| Late-result handling | Preserve both the observation and the reconciliation decision | M3 |
| Retention and evidence deletion | Explicit administrator policy with visible missing/deleted evidence states | M4 |

## 9. Effort and dependency notes

Initial planning allowance: 6-10 engineer-weeks for one experienced engineer familiar with the codebase, one supported SQL backend, and the existing single-server topology. This is incremental foundation work, not an estimate for every remaining v0.1 feature. Reestimate after the database and dispatch-boundary decisions are resolved.

This is a multi-week persistence and execution-consistency project, not a table-mapping change. The estimate depends most on the selected database, existing runtime coupling, and the delivery guarantees actually supported by transports.

Split implementation into independently reviewable milestones. SQL task storage and readback should land first, while preserving the planned transaction and recovery boundaries. Avoid bundling unrelated service rewrites, component changes, or a full CLI redesign into the persistence work.
