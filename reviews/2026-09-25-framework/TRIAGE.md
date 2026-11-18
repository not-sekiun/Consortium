# Consortium framework review - remediation triage

Initial triage recorded 2026-09-28 from the 31 findings in `findings/`. This is a
prioritization pass. **All five Q1 fixes are now implemented.**

Base commit: `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a`.

## Current status: 2026-11-19

Reconciled against `166ea518`, rebased onto `dev` at `91fae168`. Q1 completion is
recorded below with rebased commit IDs. Q2 and Q3 remain open; Q4 retains its contract
decisions. The 31 original entries are historical findings, not 31 outstanding fixes.
Five are implemented; the other 26 remain recorded backlog/decision items, with the
documentation qualifications below. This was a status reconciliation, not a fresh full
review. No tests or lint were run, and the rebased history has not been pushed.

The documentation remediation (`c864efe4`) clarified the pre-`on_launch` snapshot and
unbound direct listener construction, including source docstrings. Those Q4 runtime
contracts were not changed; a documentation correction does not select a new behavior.

## Axes and initial result

- **Complexity** combines implementation effort, blast radius, compatibility risk and
  unresolved contract decisions.
- **Gain** combines severity, reachability and how broadly the fix restores a relied-on
  invariant. A high-severity label does not automatically mean high gain when exposure is
  conditional on transport behavior that has not been inspected.
- **Remaining order** is focused Q2 work, with Q3 as a separate batch. Q4 waits for a contract or
  deployment decision.

```text
                 LOW COMPLEXITY                         HIGH COMPLEXITY
             +----------------------------------+----------------------------------+
   HIGH GAIN | Q1  DO FIRST                     | Q2  FOCUSED WORK                 |
             |  1 Validate before hashing       |  A Queue disk/fd accounting     |
             |  2 Copy mutable option defaults  |    plus transport backpressure  |
             |  3 Restrict metadata field scan  |  B Lifecycle/run ownership      |
             |  4 Enforce dictionary scalars    |  C Capability class config      |
             |  5 Correct on_running contract   |  D Managed subprocess teardown  |
             +----------------------------------+----------------------------------+
   LOW GAIN  | Q3  MOP-UP                       | Q4  DECIDE OR DEFER              |
             |  Encoding, cleanup, parser fixes |  A Atomic artifact publication  |
             |  Message and Payload invariants  |  B Registration size policy     |
             |  Numeric edge cases              |  C Launch snapshot semantics    |
             |  Cancellation notification nits  |  D Direct listener construction |
             +----------------------------------+----------------------------------+
```

The diagram records the original prioritization. Initial allocation: Q1 5 findings
(now implemented), Q2 8 findings, Q3 14 findings, Q4 4 findings.
Every recorded finding is mapped below.

## Q1 - Low complexity, high gain (implemented)

| # | Rebased commit | Implementation evidence |
|---:|---|---|
| 1 | `9bd8e4a4` | Choice values and list elements are validated before hashing; option regression cases added. |
| 2 | `64287320` | Generator and listener factories deep-copy omitted defaults; `test_template_default_isolation.py` added. |
| 3 | `ae5b13ef` | Presence/type checks use metadata-model fields; annotated instance-state regression added. |
| 4 | `39adff4f` | Dictionary values use scalar fallback validation when no value type is declared; regression cases added. |
| 5 | `7db786e5` | Listener/plugin `on_running` docstrings describe one invocation owning the loop. |

The original rationale for each implemented item follows.

| # | Remediation | Finding | Why it is here |
|---:|---|---|---|
| 1 | Validate choice values and list elements before set membership or duplicate detection | E med: choice/list validation hashes unchecked values | Local operation-order fix. Keeps ordinary malformed JSON inside the framework error contract instead of leaking raw `TypeError`. |
| 2 | Copy mutable defaults while resolving omitted generator parameters | C med: mutable option defaults are shared | Local copy at the resolution boundary restores per-run isolation and prevents one build from mutating its template and sibling runs. |
| 3 | Limit metadata presence checks to metadata-model fields | F med: instance annotations are treated as class configuration | Local introspection correction. Prevents valid annotated component state from failing at class definition time. |
| 4 | Apply primitive fallback validation to dictionary values when `value_type` is omitted | E med: dictionary options accept nested and arbitrary values | Local validation correction that makes implementation match the documented scalar-value contract. |
| 5 | Correct listener and plugin `on_running` docstrings to describe one invocation that owns the main loop | D med: hooks promise repeated calls but run once | Source docstring-only change with broad author-facing value. It prevents implementations from completing after a single poll due to a false lifecycle contract. |

No Q1 implementation remains. Existing regression tests were inspected as evidence of
coverage, not executed during this reconciliation.

## Q2 - High complexity, high gain

### A. Queue disk and handle accounting plus boundary backpressure

**Finding:** B high, disk-spooled payloads are nearly free to the resident-memory budget.

The framework should expose accounting and optional control mechanisms without silently
imposing deployment policy. Candidate shape:

- add an optional entry-count or spool-resource mechanism to `TaskMessagesQueue`, defaulting
  to unbounded;
- make the existing accounting comments precise about memory versus disk and handles;
- let the listener boundary choose payload, concurrency and timeout policy.

**Decision gate:** practical severity depends on shipped listener serialization and limits.
That code is under the protected `consortium/components` directory and was not inspected.
Do not settle the transport half without explicit permission to inspect that directory.

### B. Make lifecycle state, task ownership and completion one operation

**Findings:** C med, cancelling a generator leaves its active build step running; F med,
cancelled start/stop strands transitional state; F med, restart/reset detaches an unfinished
run; F med, a pending stop guard races runtime completion/failure; F low, reset retains the
previous start notification.

These should be designed and implemented together. A piecemeal state assignment is likely to
fix one interleaving while preserving another. The required invariant is that status, the
current run task, child build-step ownership, terminal hooks and wait notifications all refer
to the same run generation. Older callbacks must not mutate a newer run.

### C. Separate declared class configuration from resolved runtime configuration

**Finding:** B med, subclassing a concrete capability revalidates attributes that the base
class already rewrote into incompatible runtime shapes.

Keep author-declared `options` and MITRE identifiers separate from name-indexed or resolved
forms. This has a wider compatibility surface than the Q1 metadata correction because
serialization and component subclasses may consume the current class attributes.

### D. Give subprocesses explicit abnormal-exit ownership

**Finding:** A med, cancelled subprocess wrappers leave children running without a handle.

Buffered and streaming execution need a common cancellation/close protocol that terminates
and reaps the child while preserving cancellation. Docker engine-side work may outlive the
CLI, so the contract must distinguish local child cleanup from engine operation cancellation.

## Q3 - Low complexity, low or localized gain

Q1 is complete. Check for overlap with Q2 lifecycle work before batching these fixes.

| Finding | Initial action |
|---|---|
| A low: strict UTF-8 subprocess decoding | Add explicit encoding/error or bytes-mode mechanism; preserve the current default unless compatibility calls for a change. |
| A low: cleanup masks the original build failure | Preserve the primary exception and report cleanup failures separately. |
| A low: Linux address parser mistakes flags for interface names | Parse interface headers or structured output rather than a fixed token position. |
| B med: deep-copying a launch message duplicates or fails on `Payload` | Share the immutable payload reference while copying only mutable envelope data. This is med severity but currently latent in the known caller. |
| B low: `supported_oses` normalization is dead and mutates during iteration | Build a new normalized set using enum values case-insensitively. |
| B low: queue enqueue and activity notification can be split by cancellation | Make post-enqueue notification cancellation-safe without reversing the established lock order. |
| B low: first cancelled queue shutdown skips the second | Attempt both shutdowns, then re-raise cancellation. Coordinate with Q2-B if teardown is redesigned first. |
| B low: endpoint/remote IP merge documentation contradicts the consumer | State which value wins or add an explicit merge helper; do not silently add service-layer merging. |
| B low: `send_to_agent` type and task-ID contract disagree | Widen the annotation and either validate the task ID or explicitly document foreign-task forwarding. |
| B low: non-finite floats mutate during queue serialization | Reject non-finite values at model construction so failure is attributed to the producer. |
| B low: `Payload.read()` and iteration race on one cursor | Document one-reader-at-a-time across both APIs, or add serialization if concurrent readers are an intended feature. |
| B low: spool-backed `Payload` permits `resident_size=None` | Enforce the constructor invariant at creation time. |
| E low: NaN bypasses configured numeric bounds | Reject NaN when bounds are configured and reject NaN bounds. |
| E low: equal endpoints with an exclusive side create an empty range | Reject equality when either bound is exclusive. |

## Q4 - High complexity or decision cost, low/conditional gain

| Finding | Decision needed |
|---|---|
| A med: failed builds can delete another invocation's explicitly named output | Decide whether explicit-name concurrency is supported. If yes, use private staging plus atomic reservation/publication so cleanup removes only invocation-owned files. The UUID default already avoids the common path. |
| B med: registration data is unbounded and repeatedly rebroadcast | Size limits belong at the listener/API boundary and should default to off. The framework can separately tighten factual types (`IPvAnyAddress`, nonnegative PID) and document rebroadcast cost; those pieces can move to Q3 after the boundary policy decision. |
| B med: stored launch snapshot is captured before `on_launch` | Choose whether the public attribute means input-as-received or message-as-sent. Then rename/document or move the assignment. Do not make a mechanical change before checking component expectations. |
| D med: documented direct listener construction yields an unbound, unserializable instance | Decide whether direct construction is supported. Either provide explicit template binding or reject unbound serialization/registration with a clear domain error. Normal factory-created listeners are unaffected. |

## Triage decisions still needed

1. May the shipped listener implementation under `consortium/components/listeners` be
   inspected to settle Q2-A and Q4 registration exposure?
2. Should `task_launch_message` represent the pre-hook request or the exact message sent?
3. Is direct listener construction a supported public workflow, or should the framework make
   factory construction the only serializable path?
4. Does explicit concurrent reuse of a container artifact `output_name` need strong support,
   or is documenting the hazard sufficient?

Until those decisions are made, no Q4 item should enter an implementation plan. Q2-A can
still design the framework mechanism, but its transport policy and final gain rating remain
provisional.
