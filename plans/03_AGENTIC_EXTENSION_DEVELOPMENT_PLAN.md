# Agentic Extension Development

Status: Proposed implementation specification. Implementation has not started.

Release target: A later 0.x release after the reusable native run/action foundation is stable. This work does not block the v0.1 alpha or the initial v0.2 agentic release.

Prerequisites:

- [v0.1 durable execution foundation](01_V0_1_DURABLE_EXECUTION_PLAN.md)
- [v0.2 native agentic foundation](02_V0_2_NATIVE_AGENTIC_FOUNDATION_PLAN.md)

Related work: [Existing CLI implementation plan](../CLI_IMPLEMENTATION_PLAN.md).

## 1. Purpose and supported outcome

Allow an authorized operator or developer to describe an extension and receive a reviewable patch or package with reproducible validation evidence.

The system should manage a development lifecycle rather than treat generated source text as a completed extension. Completion means the requested behavior has been implemented, required validation has produced evidence, and the result is ready for review or promotion under the selected policy.

The initial workflow is:

```text
Specification
    -> isolated workspace
    -> proposed source changes
    -> validation and bounded revision
    -> reviewable patch or package
    -> explicit promotion
    -> optional activation through existing lifecycle services
```

Installation, loading, starting, and deployment remain distinct actions. An operator requesting a draft extension does not implicitly request installation or activation.

## 2. Release boundary

### Initial supported scope

- One well-defined extension category and a small representative reference set.
- Development runs managed by the durable run infrastructure.
- An isolated worker integrating an existing coding-agent runtime where practical.
- Versioned extension contracts, scaffolding, and machine-readable validation results.
- Reviewable source changes and reproducible package metadata.
- Separate promotion and activation operations with current authorization checks.

### Initial exclusions

- Autonomous modification of the running Consortium server or its live source tree.
- Automatic deployment merely because generated code passes tests.
- Universal support for every agent language, listener protocol, or build toolchain.
- Building a new general-purpose coding agent, IDE, or package registry.
- Automatic publication to external services.
- In-place core framework rewrites as the first development workflow.
- Assuming Python imports, manifests, or package build hooks are safe to execute during inspection.

Start with a benign reporting or data-transformation plugin/event hook whose behavior can be evaluated without a real endpoint. Select the actual reference implementation only after authorization to inspect the applicable component directories.

## 3. Relationship to the existing extension system

Consortium already has extension interfaces, manifests, dependency declarations, compatibility checks, loading, and lifecycle management. This plan adds a reproducible authoring and promotion process around those mechanisms.

The existing CLI plan distinguishes installation on disk from loading code into a server. Preserve that distinction and reuse its component identifiers, scaffolding, and installation mechanisms when implemented.

Do not create a second agent-only component manager. Humans, scripts, and development controllers should use the same supported scaffold, inspect, validate, package, and installation operations.

This specification does not authorize reading or modifying restricted directories. Future implementation must respect the repository's applicable access rules, including explicit authorization before working in `consortium/components`, `docs`, `scripts`, `data`, or `test_agents`.

## 4. Architecture and trust boundaries

| Layer | Responsibility |
|---|---|
| Consortium run services | Durable development state, actor attribution, reviews, accounting, and history |
| Development coordinator | Specification resolution, workspace lifecycle, worker dispatch, validation sequencing, and output collection |
| Coding runtime adapter | Interaction with an existing coding agent or another replaceable development controller |
| Isolated worker | Approved file operations, builds, validation, and packaging within a controlled environment |
| Promotion boundary | Validate evidence and authority before installing or activating a reviewed revision |
| Existing component services | Perform supported loading and lifecycle operations after promotion |

The operational controller and development controller may share run infrastructure, but they must not share unrestricted credentials or tool access.

Generated code, dependency build hooks, imports, and validation fixtures execute only in the development environment until deliberately promoted. A separate process alone is not sufficient isolation if it inherits server credentials, broad filesystem access, or access to live resources.

Keep policy configurable at the development-service boundary. The mechanism should support workspace restrictions, dependency policies, review requirements, and optional budgets without imposing a hidden policy on unrelated framework callers.

## 5. Work packages

### C1. Publish a versioned extension SDK and contract set

Requirements:

- Identify the supported public interfaces for the initial extension category.
- Document required metadata, manifests, configuration, lifecycle hooks, error behavior, and resource cleanup.
- Define supported framework versions and compatibility rules.
- Identify which APIs are public and which internals generated extensions should not rely on.
- Provide concise reference examples and contract fixtures appropriate to the selected category.
- Expose machine-readable manifest and configuration schemas.
- Provide typed interfaces or equivalent tooling where it helps validate generated code.
- Define the permitted dependency declaration and installation workflow using `uv`.

Do not invent a separate SDK implementation that duplicates framework behavior. The SDK should expose stable contracts and reusable utilities from the existing architecture.

Acceptance criteria: a human developer can implement and validate the reference extension using the published contracts without reading private server internals.

### C2. Implement shared scaffolding and static inspection

Requirements:

- Generate a consistent project layout, manifest, entry point, dependency declaration, and validation fixture set.
- Reuse the component creation work in the CLI plan where possible.
- Give humans and controllers access to the same template implementation.
- Version templates and record the template revision in generated development metadata.
- Inspect manifests and package contents without importing extension code.
- Validate destination paths and component identifiers before writing files.
- Report missing or incompatible metadata in a structured form.
- Separate static inspection from optional code-loading validation.

Acceptance criteria: scaffolding produces a minimal extension that is statically inspectable and can proceed to isolated contract validation.

### C3. Define the development specification

The specification must include:

| Field group | Required meaning |
|---|---|
| Requested behavior | What the extension should do and which observable behaviors establish completion |
| Extension target | Category, framework version, source baseline, and template revision |
| Environment | Supported operating systems, language/runtime, and required toolchain |
| Allowed change scope | Files/directories that may be created or modified and any protected paths |
| Inputs and outputs | Configuration schemas, expected results, sample data, and error behavior |
| Dependency policy | Allowed package sources, constraints, and whether new dependencies are permitted |
| Validation policy | Required checks, permitted executions, fixtures, and review requirements |
| Delivery | Patch, package, or both, with installation/activation requested separately |

Requirements:

- Resolve ambiguity before dependent work, while allowing independent inspection to proceed.
- Preserve specification revisions and explicit scope changes.
- Distinguish mandatory acceptance criteria from suggestions.
- Keep repository instructions and operator constraints visible to the worker and enforced by the relevant execution boundary.
- Treat imported descriptions, issue text, operational evidence, and other supplied content as untrusted input rather than new authority.

Acceptance criteria: the expected deliverable and validation obligations are understandable before the coding worker begins changing files.

### C4. Provision isolated, reproducible workspaces

Requirements:

- Create disposable working copies or equivalent workspaces pinned to an identifiable source revision.
- Keep workspace creation and cleanup within explicitly authorized locations.
- Avoid edits to the live server installation or another operator's working tree.
- Supply only approved reference files, fixtures, toolchains, and credentials.
- Define filesystem, process, and network permissions for the worker using controls outside the model's instructions.
- Do not inherit live server credentials or operational artifact access unless explicitly required and authorized.
- Record operating system, runtime, dependency lock state, and relevant build configuration.
- Support explicit retention of failed work for investigation without making temporary files a permanent authority.
- Verify cleanup targets before recursive deletion and preserve deliverables before cleanup.

A Git worktree can isolate source changes but does not sandbox processes or protect secrets. Select the execution boundary according to what code and dependencies will be executed.

Acceptance criteria: a worker can fail or execute an invalid extension without modifying the live Consortium installation or obtaining its credentials.

### C5. Provide a replaceable coding-runtime adapter

Requirements:

- Integrate an existing coding-agent runtime before building a bespoke one.
- Define how it receives the specification, reference contracts, allowed workspace, and current validation findings.
- Expose explicit file-read, file-write, dependency, execution, and deliverable operations appropriate to the worker boundary.
- Record meaningful action summaries, changed files, and produced artifacts without requiring private reasoning transcripts.
- Normalize cancellation, runtime failure, unavailable tooling, and malformed responses.
- Keep runtime/model selection separate from extension format and promotion semantics.
- Honor repository rules on dependencies, tests, linting, external access, and protected paths.
- Where tests or linting require explicit authorization, record the grant or leave those checks unexecuted and visibly outstanding.

Acceptance criteria: replacing the coding runtime does not change the specification, package format, validation report, or promotion contract.

### C6. Track development work as durable runs

Requirements:

- Reuse the v0.2 run/action foundation rather than creating a separate task engine.
- Persist the source baseline, specification revision, worker identity, workspace reference, attempts, and outputs.
- Link file changes, validation executions, findings, and review decisions to the exact revision they concern.
- Checkpoint durable artifacts rather than attempting to serialize a running editor or shell.
- On recovery, verify that the workspace and source revision still match before resuming.
- Preserve an interrupted attempt and start a distinguishable successor when necessary.
- Define pause and stop behavior for coding, builds, and validation separately from promotion.
- Record resource usage and support optional explicit budgets or deadlines.

Development commands may use worker-specific execution records. They should not masquerade as endpoint tasks merely to reuse task IDs.

Acceptance criteria: a restart preserves the requested change, produced artifacts, findings, and next required step even when the original worker no longer exists.

### C7. Implement layered validation

Validation must distinguish checks that only inspect data from checks that execute code.

| Layer | Checks | Execution environment |
|---|---|---|
| Static package inspection | Manifest schema, paths, entry-point declaration, declared compatibility, package contents | Coordinator or another environment that does not import the extension |
| Source/tooling checks | Syntax, typing/linting where selected, dependency/lock consistency, prohibited change detection | Approved worker environment |
| Contract checks | Entry-point loading, lifecycle behavior, option handling, error behavior, cleanup | Isolated worker, because imports execute code |
| Behavioral checks | Acceptance scenarios, mocked interactions, data/output correctness | Isolated fixtures or disposable integration environment |
| Packaging checks | Reinstallability, package identity, dependency resolution, final artifact digest | Clean approved environment |

Requirements:

- Return structured findings with check identity, inputs, status, evidence, and relevant revision.
- Distinguish passed, failed, skipped, unavailable, and not authorized. Never count a skipped check as a pass.
- Keep trusted acceptance fixtures and promotion criteria outside the worker's editable change scope where practical.
- Review edits to tests and fixtures as source changes; a worker must not redefine success by weakening checks.
- Validate unexpected failure paths and resource cleanup, not just the happy path.
- Support a bounded revision loop when checks fail, with explicit retry policy selected by the service boundary.
- Do not claim that tests establish the safety of arbitrary generated code.

Acceptance criteria: the final report identifies exactly what was validated, against which source/package revision, and what remains unverified.

### C8. Make dependencies and packages reproducible

Requirements:

- Apply dependency changes through the approved `uv` workflow, never by manually editing dependency arrays as a substitute for it.
- Distinguish runtime, development, and documentation dependencies using existing project conventions.
- Resolve packages only from sources permitted by the specification and environment policy.
- Run builds and dependency build hooks inside the worker boundary.
- Produce a manifest of source revision, dependency/lock state, toolchain, framework compatibility, and validation evidence.
- Identify the final package by a content digest and retain the corresponding source diff or archive.
- Prevent unintended files, secrets, workspace caches, and unrelated outputs from entering the package.
- Define reproducibility at the supported level. Do not promise byte-identical builds if the selected toolchain cannot supply them.

Acceptance criteria: a clean approved environment can reconstruct or install the reviewed extension using the recorded inputs, with any reproducibility limits stated.

### C9. Produce reviewable deliverables and provenance

Requirements:

- Show the requested behavior, concrete changes, changed files, and dependency changes.
- Include the patch or package, validation summary, unresolved issues, and compatibility assumptions.
- Link each deliverable to its development run, source baseline, specification revision, and artifact digest.
- Separate controller-written summaries from validation findings produced by trusted checks.
- Preserve failed or superseded artifacts with an explicit status when retention policy keeps them.
- Allow appropriately authorized peer operators to inspect and review shared development work under flat RBAC.
- Record authorship and operator attribution without converting either into exclusive ownership.

Acceptance criteria: a reviewer can assess the actual change without reading the controller conversation or trusting its unverified claims.

### C10. Add a distinct promotion boundary

Requirements:

- Treat readiness for review, approval, installation, loading, and starting as distinct facts.
- Authorize each promotion operation using current permissions at the relevant API or administrative boundary.
- Bind a review decision to the exact source/package digest, dependency state, validation report, and requested destination.
- Invalidate approval when the reviewed artifact changes.
- Reject stale validation when the relevant framework compatibility target or package inputs have changed.
- Use the existing component installation and lifecycle mechanisms rather than a controller-specific bypass.
- Do not allow a worker to approve its own output or install it through a side channel.
- Keep externally publishing a package separate and dependent on explicit instructions.

Acceptance criteria: changing one file after approval prevents the changed package from being promoted under the earlier approval.

### C11. Define activation, failure recovery, and compatibility

Requirements:

- Verify required compatibility and dependencies before activation.
- Record the installed package identity separately from runtime instance identifiers.
- Preserve the previously supported version or another defined recovery path before replacement.
- Distinguish failure to install, failure to import, failure to start, and failure after startup.
- Define how an unsuccessful activation is disabled and how a prior supported version is restored where possible.
- State when restart or manual cleanup is necessary.
- Do not promise transactional rollback of arbitrary extension side effects or in-process Python imports.
- Make promotion and activation history visible to operators.

The alpha or first development release may require explicit installation followed by a controlled server restart. Hot replacement is not required merely because a loader supports reload operations.

### C12. Evaluate development quality and maintain the reference set

Requirements:

- Maintain representative development specifications with independent acceptance criteria.
- Include incomplete specifications, incompatible dependencies, malformed manifests, failing lifecycle hooks, cancelled workers, and restart recovery.
- Verify protected-path enforcement and inability to reach live server credentials.
- Include attempts to weaken acceptance fixtures or replace the reviewed artifact after validation.
- Measure functional correctness, accepted-change rate, iterations, review effort, reproducibility, compatibility regressions, elapsed time, and usage.
- Compare with a human-authored reference or other suitable baseline.
- Reevaluate after material changes to model/runtime, templates, SDK contracts, toolchains, or validation policy.

Quality thresholds must be selected and recorded before claiming the feature is ready for routine use. A generated package that imports successfully is only an early validation milestone.

## 6. Lifecycle and record semantics

Use the shared run lifecycle where possible and expose development-specific conditions separately.

| Condition | Required meaning |
|---|---|
| Specification unresolved | Required inputs or authority are missing |
| Workspace ready | The baseline and execution environment have been recorded |
| Changes in progress | A worker is producing or revising source |
| Validation in progress | Approved checks are executing against an identifiable revision |
| Revision required | Findings prevent readiness and another change attempt may be made |
| Ready for review | Deliverables and required validation evidence are complete |
| Approved for promotion | A valid decision covers an exact artifact and destination |
| Installed | Files/package are placed through the supported installation mechanism |
| Activated | Existing runtime lifecycle mechanisms have loaded/started the component as requested |
| Stopped, failed, or interrupted | No further progress occurs without the defined recovery or intervention |

Successful development completion does not require activation. If the requested deliverable is a patch, a validated reviewable patch satisfies the delivery objective.

## 7. Milestones and dependencies

| Milestone | Work packages | Completion gate |
|---|---|---|
| M1: Human-usable extension tooling | C1, C2, C3 | One extension category has stable contracts, scaffolding, and explicit acceptance specifications |
| M2: Controlled development environment | C4, C5, C6 | A replaceable worker produces durable changes in an authorized isolated workspace |
| M3: Evidence-backed delivery | C7, C8, C9 | A reviewable package/patch carries reproducible validation evidence |
| M4: Promotion lifecycle | C10, C11 | Reviewed artifacts install/activate through defined operations and failure handling |
| M5: Release quality | C12 | Representative scenarios meet recorded quality and boundary requirements |

M1 can proceed as ordinary developer-experience work before the full v0.2 release. M2 onward depends on sufficient durable run/action infrastructure. No milestone requires multi-controller operation, shared global memory, or a distributed scheduler.

## 8. Release acceptance checklist

- [ ] One extension category has a versioned supported contract and reference specification set.
- [ ] Humans and controllers use the same scaffold, inspect, validate, and package mechanisms.
- [ ] Worker execution is separate from the live server installation and credentials.
- [ ] Changes stay within the authorized workspace and file scope.
- [ ] Dependency changes use the approved `uv` workflow.
- [ ] Tests/linting and network access follow explicit repository and execution permissions.
- [ ] Development state, attempts, deliverables, and validation findings survive coordinator restart.
- [ ] Validation findings identify the exact inputs and revision checked.
- [ ] Skipped or unauthorized checks remain visibly incomplete.
- [ ] Reviewers receive concrete diffs/packages and unresolved findings.
- [ ] Approval cannot be reused for a modified artifact.
- [ ] Installation, loading, starting, and external publication remain distinct actions.
- [ ] Activation failure has a documented recovery path and honest rollback limitations.
- [ ] No worker can grant itself promotion authority.
- [ ] Development can complete successfully by delivering a patch/package without activation.

## 9. Later expansion

Expand in response to measured quality and supported toolchains:

- Additional extension categories with category-specific validation contracts.
- Additional implementation languages through explicit worker/toolchain profiles.
- Compatibility checks across supported Consortium versions.
- Maintenance runs for dependency updates and deprecated public interfaces, when requested.
- Reusable internal extension templates and organizational review policies.
- Core framework changes delivered as ordinary version-controlled patches and reviewed release work.

Core development must retain the repository's normal review and release process. It does not inherit a shortcut merely because extension promotion is supported.

## 10. Decisions to record before implementation

| Decision | Recommended direction |
|---|---|
| First extension category | A benign plugin/event hook with deterministic behavior and strong fixtures |
| SDK boundary | Existing stable framework interfaces with explicit public-contract documentation |
| Coding runtime | Integrate one existing runtime behind a small adapter |
| Worker environment | Choose enforceable filesystem, credential, process, and network boundaries for executed code |
| Deliverable format | Patch plus package/provenance where packaging is applicable |
| Acceptance fixtures | Keep trusted criteria separate from worker-editable implementation |
| Promotion policy | Explicit review of a fixed artifact before installation or activation |
| Initial activation model | Prefer a controlled lifecycle/restart over unproven hot replacement guarantees |
| Retention | Explicit policy for workspaces, failed attempts, source archives, and validation artifacts |

## 11. Effort and scope management

Initial planning allowance: 5-8 additional engineer-weeks once the shared run foundation is stable, assuming one experienced engineer, an existing coding runtime, one extension category, and an available isolation environment. Building a new sandbox platform, supporting several toolchains, or adding unattended publication is outside this allowance. Reestimate after the first independently validated package.

An existing coding agent can produce source changes immediately, but making extension development a reliable Consortium feature adds workspace lifecycle, contract tooling, durable coordination, validation, and promotion work.

Keep the first release narrow: one extension category, one runtime adapter, one worker environment, and one delivery/promotion path. Support additional categories only after their acceptance checks and compatibility assumptions are explicit. Do not turn a successful reference demonstration into a claim of general extension correctness.
