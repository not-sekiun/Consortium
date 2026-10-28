# Client infrastructure design review

Date: 2026-10-02. Base commit: 149f5f88a76327a6566a3f132c029277d7fff57e. Effort: high.
Skill: C:/Users/angus/.claude/skills/chunked-review/SKILL.md.

## Goal and scope

Review maintainability and design of BaseCommand, interpreter machinery, context and signal contracts, navigation, event wiring, session ownership, transport and generic supporting utilities. Actual implementations and registration modules under consortium/client/commands are excluded from reading and review. Domain command utilities are deferred, except shared options/argparse machinery. No application changes, test execution, linting, network requests or dependency installation.

AGENTS.md and CLAUDE.md govern this review. Never read consortium/components, docs, scripts, data or test_agents. The user's explicit request authorizes reading the chunked-review skill outside the project; otherwise stay within the project. Python 3.14 unparenthesized multiple exceptions are valid. Do not impose ownership authorization or default framework limits. Existing reviews were searched for related client issues; previous major reviews cover server/framework, not this client scope.

## Chunks

- A-repl-machinery: Command contracts, input pipeline, REPL lifecycle and navigation. Exact files and LOC are recorded in progress.json.
- B-interpreter-events: Interpreter wiring, event lifecycle and dynamic option machinery. Exact files and LOC are recorded in progress.json.
- C-session-transport: Session ownership, REST transport, startup and presentation infrastructure. Exact files and LOC are recorded in progress.json.

Order follows dependency blast radius. File boundaries keep the foundational chunk slightly below the skill's approximate 1,500-2,500 LOC target if needed. One background reviewer at a time.

## Resume procedure

1. Read progress.json, the source of truth, and the repository instructions.
2. Reset an in_progress chunk to todo only when its reviewer is gone.
3. Set the first unfinished chunk to in_progress.
4. Launch one reviewer with its exact file list, goal, exclusions, base commit and this template.
5. Reviewer writes findings/<chunk-id>.md directly. Other allowed client files may be read only to confirm an in-scope issue; do not review excluded commands.
6. Verify the file exists, then record done, reviewed_commit and reviewed_at.
7. When all chunks are done, reconcile duplicate findings and write SUMMARY.md with severity counts, cross-cutting themes, source links and a staged refactoring direction. Do not create git commits.

## Review checklist

- Responsibility boundaries: mechanism versus policy, dependencies, globals, extensibility.
- Command contracts: parser lifecycle, metadata, registration, context types, dispatch and results.
- State: explicit ownership, shared versus interpreter-local state, transition behavior.
- Lifecycle: enter/exit symmetry, partial initialization, exception and cancellation cleanup.
- Events: transport ownership, request/reply handling, callback execution, subscriptions and cache freshness.
- Error handling: recoverable versus fatal errors, observable failures, consistent contracts.
- Concurrency: shared state, snapshot/event races, task lifecycle and completion.
- Security, information leaks, crashes, injection and path handling only where directly relevant to reviewed infrastructure. Respect flat RBAC and operator trust.
- Simplification: repeated wiring, hidden side effects, factorable patterns, unnecessary abstractions.
- Recommendations must name concrete current costs and a proportionate migration. Distinguish verified defects from optional design improvements. Skip lint-only nits and speculative command claims.

## Findings template

# <chunk id>: <theme>

Reviewed at commit <sha> on <date>. Effort: high.
Files: <list or exact ledger scope reference>.

## Findings

### <stable id> [SEV: high|med|low] <title>
- **File:** path:line or line range. Cite every relevant site.
- **Category:** design | error-handling | crash | security | info-leak | dos | perms | injection
- **What:** defect or design cost, with evidence.
- **Failure scenario:** concrete trigger and result.
- **Fix:** proportionate suggested direction.
- **Confidence / verification:** static evidence and any remaining uncertainty.

Use high for broad failure/data loss, med for meaningful behavior or architectural cost, low for bounded improvements. Keep optional structural suggestions in Design notes unless a concrete cost supports a finding.

## Design notes

Describe useful existing boundaries and concrete incremental improvements, with source citations.

## Notes

Deferred scope, uncertain behavior and verification limits. No tests or lint were run.
