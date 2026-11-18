# Framework review summary

## Remediation status as of 2026-11-19

Reconciled against `166ea518`, rebased onto `dev` at `91fae168`. All five Q1 items in
[TRIAGE.md](TRIAGE.md) are implemented: validation before hashing (`9bd8e4a4`), copied
mutable defaults (`64287320`), metadata-field checks (`ae5b13ef`), dictionary scalar
validation (`39adff4f`) and the `on_running` contract (`7db786e5`).

Q2 lifecycle/cancellation, queue accounting, capability configuration and subprocess
ownership remain open, as does the Q3 batch. Q4 decisions remain pending. Later
documentation work (`c864efe4`) clarifies the existing launch-snapshot timing and direct
listener-construction limitation; it does not change those runtime contracts.

The counts below describe the original 31 findings. Five are implemented; 26 remain
recorded backlog/decision items, not 26 newly verified defects. No tests or lint were run
for this status reconciliation. Original findings and review ledgers remain historical.

## Original review

Completed 2026-09-28 against `0cf087c2ec6ec1c8d620e9c32a412d052c91aa1a`.
All seven chunks in [progress.json](progress.json) are done. The scope is the framework
file set recorded in that ledger; server and test sources were consulted only to confirm
framework findings.

## Completion and recorded findings

| Chunk | Reviewed | High | Medium | Low |
|---|---|---:|---:|---:|
| [A: utilities](findings/A-utils.md) | 2026-09-28 | 0 | 2 | 3 |
| [B: agent messaging](findings/B-agent-messaging.md) | 2026-09-25, preserved | 1 | 4 | 8 |
| [C: agent runtime](findings/C-agent-runtime.md) | 2026-09-28 | 0 | 2 | 0 |
| [D: listeners, plugins, hooks](findings/D-listeners-plugins-hooks.md) | 2026-09-28 | 0 | 2 | 0 |
| [E: options](findings/E-options.md) | 2026-09-28 | 0 | 2 | 2 |
| [F: lifecycle and logging](findings/F-lifecycle-logging.md) | 2026-09-28 | 0 | 4 | 1 |
| [G: exceptions](findings/G-exceptions.md) | 2026-09-28 | 0 | 0 | 0 |
| **Total: 31 recorded findings** | | **1** | **16** | **14** |

These are counts of report entries, not a newly approved remediation plan. Design notes
and cross-references are not counted. The resumed review produced 18 findings across
A/C/D/E/F/G; B's 13 entries and original confidence qualifications were preserved, not
independently re-reviewed during this run.

The sole recorded high finding is B's disk-spooled payload resource-exhaustion concern.
Its practical severity remains conditional on transport behavior in excluded component
code. A resident-memory budget is not a disk or handle budget; that distinction alone
does not justify mandatory framework limits. B's registration-size concern likewise
needs boundary-policy triage. Neither is a confirmed exploit in a deployed listener.

## Issues to examine first

1. **Cancellation and task lifetime across layers.** [F](findings/F-lifecycle-logging.md)
   records cancelled start/stop hooks leaving transitional states, restart/reset detaching
   unfinished runs, and pending stop guards racing runtime completion or failure.
   [C](findings/C-agent-runtime.md) records a shielded build step surviving generator
   cancellation. [A](findings/A-utils.md) records subprocess children surviving cancellation
   without an accessible handle. These are distinct layers of the same lifetime problem.
2. **Validation must reject inputs before operating on them.**
   [E](findings/E-options.md) records hashing unchecked container values, producing raw
   `TypeError`, and dictionary options accepting nonprimitive values when `value_type`
   is omitted. Lower-severity cases cover NaN bypassing configured bounds and impossible
   exclusive-bound configurations.
3. **Class and instance state need clear separation.**
   [C](findings/C-agent-runtime.md) records mutable defaults shared by generators and their
   template; [D](findings/D-listeners-plugins-hooks.md) identifies the matching listener
   sites without counting them twice. B's existing concrete-class inheritance finding
   extends to templates and types. [F](findings/F-lifecycle-logging.md) separately records
   ordinary annotated instance fields being treated as required class configuration.
4. **Public lifecycle and construction contracts disagree with the implementation.**
   [D](findings/D-listeners-plugins-hooks.md) records `on_running` documentation promising
   repeated invocation when it runs once, and documented direct listener construction
   leaving serialization without a template binding. Normal factory-created listeners
   are correctly bound.
5. **Payload and launch-message semantics need an explicit contract.**
   Preserved [B](findings/B-agent-messaging.md) findings cover the pre-`on_launch` snapshot
   and deep-copying attached payloads. The snapshot-before versus message-as-sent decision
   remains open. Inspect these findings' confidence notes before implementing changes.
6. **Failed container builds must not remove another invocation's output.**
   [A](findings/A-utils.md) records unconditional failure cleanup colliding with another
   build's artifact when callers explicitly reuse an output name. The default UUID path
   avoids that collision. Cleanup can also mask the original build failure.

## Cross-cutting themes and boundaries

- Lifecycle state, task handles, cleanup and completion notifications should describe the
  same operation, including cancellation and overlapping operations.
- Validate declarations without rewriting inherited author-facing configuration into a
  different shape; avoid unintentionally sharing mutable resolved values across instances.
- Keep runtime behavior, public hook documentation and error contracts aligned.
- Resource accounting and optional control mechanisms can be useful without imposing
  default caps. Transport policy and remote-agent trust enforcement remain at the boundary.
- Peer RBAC and metadata-only ownership remain intentional. No ownership restriction is
  proposed. Parameter-secret redaction and repository source-path confinement retain their
  existing held/deferred status in the services review.
- Existing service plans, especially reload rollback and session revocation, remain separate
  from this framework review. Already-fixed template binding and service update-dictionary
  behavior were not reopened.

## Recovery and review limitations

- Restarted A and C from their interrupted ledger entries. Re-reviewed and replaced D's
  interrupted draft, withdrawing unsupported high-severity documentation claims and
  speculative shared-event races; moved duplicates to cross-references. Preserved completed B.
- Reviewed E, F and G, saving each findings file before marking the ledger entry done.
  The manifest status table now agrees with the ledger.
- This was a static review. No tests, lint, runtime probes, application imports, dependency
  changes, source-code edits or commits were performed. Reports state uncertainty where
  behavior or exposure needs further confirmation.
- Protected component, docs, scripts, data and test_agents directories were not reviewed.
  In particular, shipped listener behavior was not inspected. The older scan named
  `CLAUDE-SECURITY-20260819-074658` was unavailable for cross-checking.
- Review is saved and complete. No remediation has started; work stops here as requested.
