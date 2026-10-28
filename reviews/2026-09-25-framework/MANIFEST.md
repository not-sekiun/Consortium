# Consortium framework review — 2026-09-25

Incremental, resumable security + correctness review of **`consortium/framework/`** — the
framework primitives that components are built on and that services compose.

Companion to `reviews/2026-09-23-services/`, which covered the service layer. This review
deliberately does **not** re-cover `consortium/server/`; where a framework defect is only
exploitable through a service, the finding says so and cites the service call site without
reviewing that service.

- **Base commit:** `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a` (branch `fix/code-review-fixes`)
- **Effort:** high (bugs + security; C2 threat model)
- **Ledger:** `progress.json` is the source of truth for what's done.
- **Total scope:** 11,538 LOC across 74 files, split into 7 chunks.

## How to run / resume (for me, the user, or a future agent)

1. Open `progress.json`. Find the **first chunk with `status: "todo"`** (a stuck
   `in_progress` chunk whose agent is gone counts as `todo` — re-running is idempotent
   because findings files are overwritten wholesale).
2. Review **only that chunk's files** against the [checklist](#review-checklist) below.
   Keep the working set small — one chunk fits comfortably inside usage limits.
3. Write results to the chunk's `findings_file` using the
   [findings template](#findings-file-template).
4. In `progress.json`, set that chunk's `status: "done"`, `reviewed_commit` to the
   `git rev-parse HEAD` it ran against, and `reviewed_at` to today.
5. Repeat until no `todo` chunks remain, then write `SUMMARY.md`.

A dead session loses **at most one chunk**. The next agent starts cold from the ledger,
not from context — a stale prompt cache is irrelevant.

## Chunks (review order: blast radius first)

| Order | ID | Theme | LOC | Status |
|---|---|---|---|---|
| 1 | `A-utils` | Randomness, shell invocation, paths, networking, containers | 922 | done |
| 2 | `B-agent-messaging` | Agent protocol surface: message models, capabilities, task queue | 1,552 | done |
| 3 | `C-agent-runtime` | Generator build pipeline, templates, types, hooks, resource limits | 1,488 | done |
| 4 | `D-listeners-plugins-hooks` | Listener transports, plugin base, event hooks | 1,611 | done |
| 5 | `E-options` | Option validation and coercion (operator + component input) | 2,051 | done |
| 6 | `F-lifecycle-logging` | Component life cycle state machine, event logging, signals | 1,575 | done |
| 7 | `G-exceptions` | Framework exception hierarchy, message/detail construction | 2,339 | done |

Order rationale (C2 threat model). `A-utils` is first because a weakness in randomness,
shell quoting or path joining is inherited by every caller in the tree and is the cheapest
thing to get catastrophically wrong. `B` and `C` follow because they sit on the **agent
trust boundary** — remote agents are fully untrusted, and message parsing plus the build
pipeline is where their input first becomes framework state. `D` is the transport and
plugin-code surface. `E` and `F` are operator-input validation and state-machine
correctness. `G` is last and runs at medium effort: it is largely repetitive exception
definitions, where the live question is information leakage in messages and `detail`
payloads, not logic.

## Scope boundaries

Per `AGENTS.md`, **do not read or modify** `consortium/components`, `docs`, `scripts`,
`data`, `test_agents`. Reviewers may read `consortium/server/` and `tests/` **only to
confirm** whether an in-scope framework issue is reachable or already mitigated — not to
report findings about them.

Do not run tests, linting or any other command against the repo. This is a read-only
review.

## Review checklist

Per chunk, look for:

- **Agent trust boundary** — remote agents are untrusted. Anything parsing, sizing,
  indexing or dispatching on agent-supplied data is hostile input.
- **Injection / RCE** — dynamic import, `eval`/`exec`, unsafe deserialization, format-string
  and shell-command construction, plugin/component code trust.
- **Path traversal** — user- or agent-controlled segments in payload/artifact/build paths.
- **Weak randomness** — `random` where `secrets` is required (IDs, tokens, keys, nonces),
  insufficient entropy, predictable seeds.
- **DoS** — unbounded input, unbounded queues/buffers, missing size caps on decode paths,
  expensive work driven by an untrusted counter.
- **Concurrency** — races on shared state, TOCTOU, class-level state shared across
  instances, awaits that interleave with a check, unsynchronized mutation of shared
  collections.
- **Crashes** — unhandled exceptions escaping a hook or background task, `None`/`KeyError`
  on absent fields, type confusion from deserialized data.
- **Error handling** — swallowed exceptions, partial-failure/inconsistent state, a failed
  step leaving a half-built object registered.
- **Information leaks** — secrets, internal paths, tracebacks or build parameters reaching
  logs, event payloads or exception `detail` dicts.
- **Correctness** — logic bugs, wrong boundary conditions, contracts the docstring promises
  but the code does not keep.
- **Design / simplification** — duplicated boilerplate, factorable patterns, inconsistent
  shapes across sibling primitives.

Weigh findings against the repo's stated **design philosophy** (`AGENTS.md`): complexity is
opt-in, mechanism belongs in the framework and policy at the boundary, limits are
parameterized and default to off, and documenting a hazard is preferred over removing the
caller's choice. A missing cap in the framework is therefore **not automatically a finding**
— say where the policy should live instead.

Likewise the **authorization model**: all operators are peers and there is deliberately no
per-resource ownership check. Do not report a missing ownership check as a gap. This does
not relax the agent trust boundary.

Cross-reference `AGENTS.md`, the prior services review
(`reviews/2026-09-23-services/SUMMARY.md`, `TRIAGE.md`, `PLAN.md`, `Q2-PLAN.md`), the range
reviews (`reviews/2026-09-24-range-review.txt`, `reviews/2026-09-25-full-range-review.txt`)
and the prior scan `CLAUDE-SECURITY-20260819-074658` to avoid re-reporting known or
already-fixed items. Note in particular that per-instance template binding, component-loader
containment, atomic JSON writes, log redaction and the repository lock are **already fixed**.

Keep to the chunk's effort level: `high` = broad coverage, uncertain findings allowed if
flagged; `medium` = high-signal issues only, skip nitpicks and anything `ruff`/a
typechecker would catch.

## Findings file template

```markdown
# <chunk id> — <theme>

Reviewed at commit <sha> on <date>. Effort: <level>. Files: <list>.

## Findings

### [SEV: high|med|low] <one-line title>
- **File:** path:line  (REQUIRED on every finding — file + approximate line or line-range,
  e.g. `foo.py:118-134`; rough is fine, but never omit it. List each site if it spans several.)
- **Category:** security | info-leak | dos | crash | perms | injection | error-handling | design
- **What:** the defect in one or two sentences.
- **Failure scenario:** concrete inputs/state -> wrong or unsafe outcome.
- **Fix:** suggested direction (brief).
- **Confidence:** high | medium | low — and what would settle it if not high.

(Most severe first. If none: "No issues found. Checked: <what>.")

## Design notes
- Simplification/cleanup opportunities, factorable duplication, inconsistent sibling shapes.

## Notes
- Deferred / uncertain / needs a human. Anything read outside the chunk to confirm a finding.
```
