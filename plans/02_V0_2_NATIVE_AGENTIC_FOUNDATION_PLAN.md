# v0.2: Native Agentic Workflow Foundation

Status: Proposed implementation specification. Implementation has not started.

Release target: v0.2, with a staged path for later 0.x releases.

Prerequisite: [v0.1 durable execution foundation](01_V0_1_DURABLE_EXECUTION_PLAN.md).

Follow-on: [Agentic extension development](03_AGENTIC_EXTENSION_DEVELOPMENT_PLAN.md).

## 1. Purpose and product definition

Introduce native objective-driven workflows while keeping execution, authorization, and durable state under Consortium's control.

An operator defines an objective and scope. A controller interprets observations and proposes actions. Consortium validates and records those actions, executes supported work, collects evidence, and tracks progress against explicit completion criteria.

A native agentic feature must change who can decide the next step. Natural-language command translation and result summarization are useful features, but do not by themselves satisfy this plan.

Use distinct terms throughout the API and interface:

| Term | Meaning |
|---|---|
| Agent | Existing remote endpoint represented by Consortium |
| Controller | Human, deterministic logic, or model-backed software proposing the next workflow action |
| Run | Durable execution of an objective across observations and actions |
| Action | A proposed invocation of one supported operation |
| Task | Existing unit of endpoint execution |
| Observation | A recorded result, state snapshot, or other piece of evidence available to the controller |

Not every action produces an endpoint task. Reading an existing artifact or producing a report can advance a run without issuing new endpoint work.

## 2. Required v0.2 scope

- Durable objective-level runs and action records.
- A controller-neutral execution interface.
- A curated machine-readable operation catalogue.
- An authorized boundary between controller proposals and execution.
- Review, intervention, pause, stop, recovery, and evidence-backed completion.
- One supported model integration and one narrow authorized workflow.
- Evaluation against both normal behavior and interruption/failure scenarios.
- Continued operation of the framework when no model integration is configured.

The first supported workflow should be a bounded inventory and evidence-backed reporting task in an authorized assessment environment. It should have an independently checkable expected result.

## 3. Non-goals for the first native release

- Models embedded into endpoints or a new transport protocol solely for AI support.
- General unattended offensive operation or universal autonomy claims.
- A swarm of controllers, shared global memory, or automatic controller creation.
- A dependency on a vector database or retrieval system for every run.
- Rewriting existing tasking, repository, listener, or capability services around a model SDK.
- Automatic installation or execution of generated extensions.
- Guaranteed determinism of model outputs or exactly-once external effects.
- A distributed execution platform unless deployment requirements independently justify it.

## 4. Dependency gate from v0.1

Native execution must not become a production feature until the following guarantees are available:

| Foundation | Needed by v0.2 |
|---|---|
| Durable tasks and outcomes | Runs can reconstruct what work was accepted and what result was recorded |
| Interruption and uncertain outcome semantics | A restarted controller does not blindly repeat work |
| Submission idempotency | A retried action can reconcile with its original accepted task |
| Stable API contracts | Controllers use structured requests and results rather than terminal parsing |
| Durable history and evidence references | Operators can review the facts behind decisions and reports |
| RBAC and revocation | Automation cannot retain authority after its authorization becomes invalid |

Research prototypes can proceed earlier in read-only or simulated environments. They must not be treated as satisfying this dependency gate.

## 5. Architectural division

### Core owns mechanism and durable facts

- Run and action lifecycle semantics.
- Persistence, transaction boundaries, work claiming, and recovery.
- Links to tasks, observations, and evidence.
- The execution boundary and integration with authenticated authorization.
- Review/intervention records and accounting.
- Public API and event contracts.

### Replaceable integrations own controller behavior

- Model provider calls and provider-specific error translation.
- Planning strategies and prompt templates.
- Context preparation and optional retrieval.
- Domain-specific workflow guidance.
- Alternative controller runtimes.

An existing `BasePlugin` is a trusted server extension with broad service access. It is not a security boundary. A model-facing controller must receive a deliberately restricted operation interface, not the complete services dataclass.

Start with a controller worker outside the live server process where practical. A trusted plugin can integrate that worker, but process separation only becomes meaningful isolation when its credentials and operating-system permissions are also constrained.

Avoid a universal agent framework abstraction. Introduce the smallest controller contract that the first workflow and its evaluation need.

## 6. Work packages

### B1. Add durable run records and lifecycle

Requirements:

- Persist objective, selected scope, acceptance criteria, initiating actor, controller configuration reference, lifecycle state, and timestamps.
- Record model/controller configuration versions without storing credentials in run rows.
- Associate existing tasks with runs without making standalone tasks depend on a run.
- Record objective and scope changes as revisions rather than silently replacing their historical meaning.
- Keep controller faults distinguishable from task failures and objective failure.
- Define whether a run is waiting for results, review, operator input, or controller availability.

Lifecycle semantics must cover:

| Condition | Required meaning |
|---|---|
| Ready | The run can be advanced by a controller |
| Active | The run is being advanced or has eligible work in progress |
| Waiting | Progress depends on a result, review, or external input |
| Paused | No new actions may be submitted until resumed |
| Interrupted | Progress stopped unexpectedly and requires reconciliation |
| Succeeded | Acceptance criteria were evaluated as satisfied |
| Failed | The objective could not be satisfied under the current run definition |
| Stopped | An authorized operator or explicit policy ended further progression |

These are semantic requirements, not final enum names. Avoid combining every scheduling detail into a single expanding state enumeration.

Acceptance criteria: a run can be created, inspected, paused, resumed, and recovered without a model call, using a deterministic controller.

### B2. Add durable action records and task correlation

Requirements:

- Record the proposed operation, canonical parameters, target references, controller identity/version, run revision, and a concise rationale.
- Link the proposal to the observations it relied on.
- Record validation, review, authorization, submission, and resolution as distinguishable facts.
- Assign stable action IDs and correlate submitted endpoint work with its actual task ID.
- Require explicit preconditions where an action depends on a prior observation or resource revision.
- Invalidate stale proposals when relevant scope, parameters, capability contracts, or review requirements change.
- Distinguish a new attempt from a retry of an existing accepted action.
- Support operations that return evidence without creating a task.

Acceptance criteria: after a crash, the system can identify whether an action was only proposed, was accepted for execution, or still has an uncertain outcome.

### B3. Define the controller interface

The conceptual controller input is a versioned snapshot of the objective, current run state, permitted operation catalogue, relevant observations, and prior action outcomes.

The conceptual response is one of:

- Propose an action.
- Request missing operator input.
- Wait for existing work.
- Submit a completion assessment with evidence references.
- Report inability to continue.

Requirements:

- Use structured input/output contracts, not executable code or unconstrained service calls.
- Treat a controller response as a proposal requiring server-side validation.
- Keep provider request lifetimes separate from database transactions.
- Handle malformed responses, provider unavailability, and cancelled inference explicitly.
- Record the configuration revision that produced a response.
- Make a deterministic controller and a recorded-response controller available for validation.
- Do not require storing private chain-of-thought. Preserve action rationale, observable inputs, outcomes, and configuration provenance instead.

Acceptance criteria: the same run semantics work with a deterministic controller and one model-backed controller.

### B4. Publish a curated operation catalogue

Requirements:

- Describe each exposed operation with stable identity, description, argument schema, result contract, and compatibility version.
- Describe declared prerequisites, side effects, expected evidence, and repeatability where the framework can establish them.
- Expose only operations supported by the authenticated boundary and current run configuration.
- Identify untyped or weakly structured results explicitly rather than implying they are fully validated.
- Revalidate arguments and target availability at execution time.
- Support context-limited discovery so the controller does not receive every installed capability and historical record by default.
- Make protocol adapters optional. An MCP adapter, if added, is a transport for the same contracts rather than a second policy implementation.

Repeatability declarations and descriptions are useful metadata, not proof of safe execution. Installed extension code remains trusted code with its own compatibility and validation requirements.

### B5. Establish the authorized execution boundary

Requirements:

- Authenticate the effective actor for each action and check current role permissions at the API boundary using the existing authorization model.
- Validate run scope and explicit action policy independently of the model's rationale or self-assessed confidence.
- Keep operator permissions separate from run configuration. A controller cannot increase either by changing its proposal.
- Preserve flat RBAC: authorized peers may inspect, review, redirect, or stop shared runs according to role permissions. The run creator does not become its exclusive owner.
- Treat actor attribution as historical metadata, not an access-control input.
- Define authority for a run that outlives the initiating client connection. Do not preserve a copied role or expired session as indefinite authority.
- For an initial session-bound mode, suspend advancement when that authorization is no longer valid. Unattended operation requires a separately defined identity/delegation lifecycle.
- Ensure plugin entry points and internal adapters cannot accidentally bypass the model-facing execution boundary.

Acceptance criteria: deleted/downgraded operators and revoked sessions cannot cause new actions through an already running controller. Existing work is reconciled using explicitly documented semantics.

### B6. Implement review and operator intervention

Requirements:

- Make review requirements configurable at the run/API boundary rather than mandatory for every framework operation.
- Present the exact operation, canonical parameters, target, relevant evidence, and declared effects for review.
- Bind a review decision to the exact action revision, not an unverified boolean in model output.
- Recheck authorization and review validity immediately before execution. Repeated or concurrent requests must not reuse a single-use approval.
- Allow appropriately authorized peers to reject, redirect, pause, resume, or stop a run.
- Preserve who intervened and what changed.
- Prevent a stopped or paused run from submitting newly generated actions, including inference responses that arrive late.

Stopping new decisions does not guarantee interruption of remote work already accepted. Show outstanding work and any actual cancellation capability separately.

### B7. Add scheduling, work claiming, and recovery

Requirements:

- Ensure only one eligible controller advancement modifies a run at a time in the supported deployment topology.
- Persist sufficient claim/revision information to reject stale worker responses.
- Do not keep database transactions open while waiting for model inference, operator review, or remote task completion.
- Reconstruct pending actions and observations from SQL after restart.
- Reconcile submitted actions with accepted task IDs before considering a new action.
- Treat event hooks as wake-up notifications. Missed events must not strand durable runs.
- Retry provider requests and task submissions according to their separate semantics. Repeating inference is not equivalent to repeating an external action.
- Make retry configuration explicit and surface exhausted attempts as a visible run condition.
- Record cancellation requests and handle late provider responses without submitting obsolete work.

For a single-server v0.2 deployment, durable revision checks and one scheduler may be sufficient. Multi-server leases, fencing, and failover are later requirements unless introduced by the supported topology.

Acceptance criteria: restarting at any proposal, review, submission, or result boundary leaves one explainable action history and does not blindly duplicate external effects.

### B8. Manage observations, context, and evidence

Requirements:

- Keep operator instructions, remote output, retrieved content, summaries, and controller proposals distinguishable.
- Attach provenance and contract versions to observations.
- Treat endpoint output and artifact contents as untrusted data; they cannot redefine permissions, objectives, or execution policy.
- Scope model context to relevant evidence and record what references were supplied.
- Preserve source evidence separately from lossy summaries.
- Make context reduction and omitted evidence visible enough to explain incomplete assessments.
- Apply explicit data-handling policy before sending evidence to an external provider.
- Keep credentials and unrelated account data outside provider requests and general traces.
- Provide configurable trace retention and redaction without silently destroying the durable action/evidence record.

A retrieval database is optional. Direct references and structured queries should be sufficient for the first workflow.

### B9. Evaluate objective completion

Requirements:

- Define acceptance criteria when a run is created and preserve their revisions.
- Use deterministic checks where evidence admits them.
- Where interpretation is required, record an assessment, supporting evidence, uncertainties, and unmet criteria.
- Distinguish complete, partial, inconclusive, and failed assessments as appropriate to the workflow.
- Prevent task success from automatically becoming objective success.
- Prevent an unsupported completion claim from closing the run as successful.
- Allow an authorized operator to resolve an assessment and preserve that intervention.

For the first inventory/reporting workflow, evaluate coverage, missing evidence, factual correctness, and unsupported claims against a known reference environment.

### B10. Integrate a model provider and account for usage

Requirements:

- Support one provider through a replaceable adapter before adding several.
- Normalize provider errors while retaining useful diagnostic detail.
- Record model identifier, configuration revision, request timing, and reported usage where available.
- Keep measured usage separate from estimated financial cost. Missing usage must remain unknown rather than zero.
- Make retries and provider switching explicit because they may change behavior and cost.
- Support optional per-run budgets, deadlines, and action limits. Core defaults remain off or unbounded; a deployment boundary may choose explicit policy.
- Specify how an enabled budget is checked with in-flight work and how overruns or unknown provider accounting are represented.
- Allow the server and ordinary client workflows to operate without provider credentials or installed optional integrations.

Do not make model selection or provider switching a database schema concern. Persist configuration references and relevant immutable execution metadata.

### B11. Add API and operator interface support

Requirements:

- Provide run creation, detail, listing/filtering, history, evidence, review, intervention, and lifecycle operations.
- Provide a visible link between a run, its proposed actions, and its actual tasks.
- Show waiting conditions and uncertain outcomes rather than only a generic spinner.
- Reuse durable history retrieval and notification reconciliation from v0.1.
- Keep direct programmatic operations available even when an interactive review UI exists.
- Keep business logic in services and use the existing client context/interpreter conventions where appropriate.

API route names and CLI commands should be finalized after lifecycle semantics, rather than letting interface naming drive the state model.

### B12. Build evaluation and rollout controls

Requirements:

- Maintain deterministic fixtures for the first workflow and recorded provider responses for regression checks.
- Evaluate normal execution, malformed proposals, unavailable capabilities, contradictory evidence, provider failure, interruption, and revocation.
- Include untrusted output attempting to alter instructions or induce out-of-scope actions.
- Compare model-driven behavior with an appropriate human-reviewed or deterministic baseline.
- Record workflow completion accuracy, intervention rate, unsupported claims, duplicate actions, recovery behavior, latency, and usage.
- Separate framework correctness checks from probabilistic model-quality evaluations.
- Version evaluation inputs, controller configuration, and acceptance thresholds together.

Roll out in this order: deterministic controller, read-only/shadow proposals, supervised workflow, then explicitly enabled limited delegation. Broader delegation requires evidence from the preceding stage.

## 7. Logical data additions

These are conceptual records, not a mandatory one-table-per-concept schema.

| Record | Purpose |
|---|---|
| Run and revisions | Objective, scope, lifecycle, configuration references, and acceptance criteria |
| Action and attempts | Proposal, validation, authorized submission, correlation, and outcome |
| Observation references | Source facts, task/result references, evidence provenance, and summaries |
| Review/intervention | Exact action review and operator changes |
| Controller invocation | Configuration provenance, timing, outcome, and usage |
| Completion assessment | Criteria evaluated, evidence, uncertainty, and final disposition |

Reuse v0.1 task outcomes and evidence storage. Avoid copying full task histories into a second parallel run store.

## 8. Milestones and release gates

| Milestone | Main packages | Gate |
|---|---|---|
| M1: Controller-neutral runs | B1, B2, B3 | A deterministic controller drives durable runs |
| M2: Authorized actions | B4, B5, B6 | Proposals cannot bypass validation, revocation, or configured review |
| M3: Durable advancement | B7, B8 | Restart and missed events do not corrupt progression |
| M4: Native workflow | B9, B10, B11 | One model-backed workflow produces a reviewable evidence-backed assessment |
| M5: Release evaluation | B12 | Published acceptance criteria and failure scenarios pass |

Acceptance requirements describe future implementation verification. Tests and linting must only be executed with the authorization required by repository rules.

## 9. v0.2 release acceptance checklist

- [ ] A run is durable independently of its current controller process.
- [ ] Standalone human tasking remains supported.
- [ ] One deterministic and one model-backed controller use the same run/action semantics.
- [ ] Every executed action links to its authorization context and recorded outcome.
- [ ] Review and intervention work for authorized peer operators.
- [ ] Revocation prevents further authorized progression.
- [ ] Pause/stop semantics distinguish future decisions from outstanding execution.
- [ ] Restart recovery reconciles accepted work before taking another action.
- [ ] Reports identify supporting evidence and unmet criteria.
- [ ] Provider configuration is replaceable and credentials do not enter durable public records.
- [ ] Usage is observable and optional limits are explicit.
- [ ] The initial workflow has measured quality and documented operating limits.
- [ ] Native agentic support can be disabled without disabling ordinary framework use.

## 10. Evolution beyond v0.2

Later release numbering should follow actual readiness. The following are capability stages, not promises tied to specific minor versions.

| Stage | Additions | Prerequisite evidence |
|---|---|---|
| Broader workflow support | More assessment/reporting workflows and stronger result contracts | Stable first-workflow quality and compatibility |
| Reusable composition | Reusable workflow definitions, deterministic branches, and explicit checkpoints | Proven run/action semantics across multiple workflows |
| Scheduling and longer lifetimes | Opt-in scheduled runs and a defined unattended authorization lifecycle | Revocation, recovery, accounting, and operational ownership of schedules |
| Controller delegation | Multiple specialized controllers with explicit task boundaries | Single-controller reliability, bounded authority, and attributable decisions |
| Shared retrieval/context | Optional evidence retrieval and scoped reusable knowledge | Proven provenance, trust handling, and measurable quality benefit |
| Deployment scaling | Multiple workers/servers and stronger coordination | A supported scaling requirement and verified claim/failover semantics |

The extension-development plan can start after the reusable run/action foundation is stable. It does not need to wait for multi-controller support, shared retrieval, or distributed deployment.

## 11. Decisions to record before implementation

- Exact run/action lifecycle representation and which conditions are separate scheduling metadata.
- Initial controller hosting model and effective actor lifecycle.
- Initial operation catalogue and first supported workflow.
- Review policy selected by the initial deployment boundary.
- Provider adapter contract and optional dependency packaging.
- Context handling, provider data policy, and trace retention.
- Evaluation corpus, measurable release thresholds, and responsibility for maintaining them.

## 12. Effort and scope management

Initial planning allowance: 8-12 additional engineer-weeks after the v0.1 dependency gate, assuming one experienced engineer, one provider, one workflow, and the existing deployment topology. A demonstration may arrive earlier; this allowance includes durable progression, authorization/review integration, and release evaluation. Reestimate after the first deterministic-controller milestone.

The first model demonstration is smaller than the durable run system required for release. Budget separately for persistence/recovery, authorization/review, and workflow evaluation rather than treating them as polishing tasks after a chat interface exists.

Keep the first release to one provider, one workflow, and the supported deployment topology. Expand when evaluations identify a concrete need. Do not make endpoint AI, a general plugin rewrite, or a new distributed execution platform prerequisites for native agentic support.
