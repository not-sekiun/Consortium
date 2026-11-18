# C-agent-runtime - Agent generator build pipeline, templates, types, hooks, resource limits

Reviewed at commit 0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a on 2026-09-28. Effort: high. Files:

- `consortium/framework/agents/base_agent_generator.py`
- `consortium/framework/agents/base_agent_template.py`
- `consortium/framework/agents/base_agent_type.py`
- `consortium/framework/agents/agent_outcomes.py`
- `consortium/framework/agents/_resource_limits.py`
- `consortium/framework/agents/base_agent_hook.py`
- `consortium/framework/agents/__init__.py`

## Findings

### [SEV: med] Cancelling a generator leaves its active build step running
- **File:** `consortium/framework/agents/base_agent_generator.py:294-319,623-629,735-744`.
- **Category:** error-handling
- **What:** A build step starts its own lifecycle task and the generator waits through `wait_until_stopped()`, which shields that task. Generator `cancel()` cancels only the generator lifecycle task; it never cancels or joins the active build step. The generator therefore reports cancellation while its build work continues.
- **Failure scenario:** A build step is awaiting compilation, upload, or an event. Calling the service's `cancel_agent_generator_by_agent_generator_id()` cancels the generator's shielded wait, marks the generator CANCELLED, and emits the cancellation event, but the step remains RUNNING and can still produce artifacts. Starting the generator again while that step remains active calls its `reset()`, which rejects the live state and sends the new generator run to FATAL. This follows from the service call at `consortium/server/services/agent_generators_service.py:565-573` and the shield at `consortium/framework/_core/components/component_life_cycle.py:258-275`.
- **Fix:** Give generator cancellation explicit ownership of active-step teardown: cancel and join the step as part of unwinding the pipeline, with cleanup guaranteed even if the generator's cancellation hook fails. Preserve shielding for ordinary callers that only wait on a component.
- **Confidence:** high; separate task creation, the shield, and the absence of active-step cancellation are explicit in the source. No runtime execution performed.

### [SEV: med] Mutable option defaults are shared by separate generators and their template
- **Status (2026-11-19, `166ea518`): implemented in `64287320`.** Generator and listener factories deep-copy omitted defaults. Regression coverage is in `tests/framework_tests/test_template_default_isolation.py`; tests were not run during this status update. The build-step cancellation finding above remains open. Evidence below describes the original revision.
- **File:** `consortium/framework/agents/base_agent_template.py:230-235,275-278`; `consortium/framework/agents/base_agent_generator.py:460-479,623-625`.
- **Category:** error-handling
- **What:** Default list/dictionary values are inserted directly into each generator's parameters without copying. The generator validates with a temporary Pydantic model but retains the original dictionary, so validation does not break the shared references. A build step mutating one run's default-valued parameter also changes the template default and other runs.
- **Failure scenario:** A template declares an optional list option `flags` with default `["release"]`. Create generators A and B without supplying `flags`, then A's build step appends a run-specific compiler flag to `parameters["flags"]`. B immediately sees the flag despite being created separately, and future generators inherit the modified default. The normal creation service forwards to this factory at `consortium/server/services/agent_generators_service.py:152-156`; `BaseOption` stores the original default at `consortium/framework/options/_base_option.py:43`.
- **Fix:** Copy mutable default values when resolving each omitted option, before passing the resolved parameters to validation or the generator. Keep declared defaults separate from per-run mutable configuration.
- **Confidence:** high; assignment and retention of the same objects are directly visible. This is separate from the already-fixed service update caller-dictionary mutation.

## Design notes

- The concrete-subclass inheritance defect already reported in B also occurs in `base_agent_template.py:122-157` and `base_agent_type.py:46-84`: class initialization converts option/capability sets into dictionaries, then descendants inherit those dictionaries where initialization expects sets. Extend the existing B repair to these sites rather than count another finding.
- `BaseAgentGeneratorBuildStep.reset()` clears timing, parameters, and its event logger before the superclass checks whether reset is legal (`base_agent_generator.py:321-327`). Validate the state before clearing fields when addressing cancellation and restart, so a rejected reset preserves the live step's metadata.
- `BaseAgentHook` is a small extension stub. No use of its trigger enum or `execution_triggers` was found in the allowed framework/server trees. Its automatic-execution docstring should be checked against the intended feature status; no runtime reachability or transport defect is inferred from it.

## Notes

- Static source review only; all seven listed files read. No source changes, tests, linting, runtime probes, network requests, or dependency changes.
- Read outside the chunk to confirm findings: lifecycle start/cancel/wait/reset/runtime-loop implementations; generator service creation and lifecycle call sites; option default storage and default-related declarations. Searched relevant framework test source for existing generator/template coverage without running it.
- Cross-referenced the prior services SUMMARY, PLAN, TRIAGE, Q2-PLAN and G-agentgen findings, both range reviews, and framework B findings. Per-instance template binding is already fixed; parameter logging is explicitly on hold; peer RBAC and unbounded policy defaults are intentional. None is re-reported here. The referenced `CLAUDE-SECURITY-20260819-074658` scan was not found among allowed repository files.
- Outcomes preserve explicit empty overrides correctly. Agent capability names are deduplicated. The shipped resource constants satisfy their declared ordering; this review does not recast their resident-memory budget as a disk or server-wide quota. No additional injection, path traversal, or remote-input parsing defect was found in this chunk.
