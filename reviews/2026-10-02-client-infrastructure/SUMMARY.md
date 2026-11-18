# Client infrastructure review

Completed 2026-10-02 at commit `149f5f88a76327a6566a3f132c029277d7fff57e`.

## Remediation status as of 2026-11-19

Reconciled against `fix/code-review-fixes` at `166ea518`, rebased onto `dev` at `91fae168`.
**A1's shared-state copying defect is implemented.** `8fa8b6b3` changed interpreter
contexts and navigation signals to dataclasses; `799c2a9b` also changed command contexts
and other internal records. Client continues to pass the same aliases and resource-command
deque into each new context. Dataclass construction retains those references.

`9949e75e` added interpreter-context identity/default-isolation tests, and the dispatch
tests cover identity through both connected and disconnected command contexts. These are
focused regression tests, not an end-to-end navigation run. They were inspected, not run,
during the status reconciliation. The subsequent A5/A6 implementation adds tests as
recorded below; no tests, lint or application execution have been run in this session.

Related progress from `dev`:

- `68316232` centralizes argument parsing and parse-time `SystemExit` handling in dispatch.
  Commands receive `context.parsed_args`; `cf880b84` adds dispatch/help regression coverage
  and the extended-help action. A5/A6 are addressed by the working-tree changes below.
- `8fa8b6b3` centralizes validated client/logging/alias JSON loading and reports malformed
  JSON, encoding, filesystem and schema errors through `ConfigLoadError`. This partially
  addresses C's configuration design note. Import-time release loading remains separate.
- A4/B3 command metadata and registration, A2/C1/C2 cleanup, B1/B2 receiver behavior and the
  remaining completion/transport findings stay open.

**A5/A6 follow-up, working tree on `166ea518`: implemented, verification pending.**
The lexer and completion traversal share a scanner with decoded values, source spans and
unfinished quote state. Empty quoted arguments and terminal backslashes are preserved;
quoted/escaped paths are completed and re-encoded for execution. Single quotes are fully
literal; backslash escaping is selective elsewhere, with `\\` still decoding to `\`.
Only space, tab, newline and carriage return separate unquoted tokens. Completion
encoding follows these rules, including apostrophes inside single-quoted suggestions.
Explicit custom completers receive their remaining document directly, including async
delegation.
Added lexer/completion regressions and alias-to-dispatch coverage. No tests or lint run.

The original total was 17 findings. A1, A5 and A6 are implemented; 14 recorded findings
remain open (1 high, 11 medium, 2 low). A5/A6 still need runtime verification. This is not
a fresh full review of the remaining findings.
The broader shared-runtime object/service-injection proposal is optional design work,
not unfinished work required to close A1's concrete identity defect.

The remaining maintainability work is to make ownership explicit: Client owns shared runtime state, ClientSession owns transports, and each interpreter owns a temporary view plus scoped subscriptions. Lifecycle, command metadata and completion responsibilities still span constructors, hooks, global objects and mutable command lists.

## Original review coverage and finding counts

Three sequential chunks reviewed 44 files / 5,320 lines. All ledger entries are complete.

| Chunk | Focus | High | Medium | Low |
| --- | --- | ---: | ---: | ---: |
| [A: REPL machinery](findings/A-repl-machinery.md) | BaseCommand, BaseInterpreter, contexts, navigation, input and completion | 0 | 5 | 1 |
| [B: Interpreter and event wiring](findings/B-interpreter-events.md) | Concrete interpreter wiring, websocket machinery and option conversion | 1 | 4 | 2 |
| [C: Sessions and transport](findings/C-session-transport.md) | Session service, REST, startup and generic presentation infrastructure | 0 | 4 | 0 |
| **Total** | **17 findings** | **1** | **13** | **3** |

This was a static design review. No tests, lint, runtime probes or network operations were run. Application source was not changed. Command implementations and registration modules under `consortium/client/commands` were not read. Domain command utilities were deferred, except shared options/argparse machinery. Protected project directories were not read. The queue-copy finding was additionally checked against project-local Pydantic source; that dependency evidence is tied to this environment rather than the Git commit.

## Highest-value changes

### 1. Give the session one websocket receiver for its entire lifetime

**B2, high; B1, medium.** An event callback can fail while making a REST request and terminate the only receiver without clearing `running` or waking response waiters. The next unsubscribe can then wait indefinitely. Separately, interpreter setup and teardown stop/start the receiver and use a direct receive path that can mistake an event for an action response.

Use a single receiver to classify frames, with explicit failure propagation to pending operations. Run callbacks through a managed dispatcher so application callbacks cannot kill the reader or block control replies. Interpreters acquire and release subscriptions. A serial request/reply exchange is sufficient without introducing protocol correlation IDs immediately; cancellation must not leave a reply available for an unrelated future request.

Evidence: [receiver and request machinery](../../consortium/client/client_websockets_events_api.py), especially lines 155-176 and 310-394; [full B findings](findings/B-interpreter-events.md).

### 2. Guarantee cleanup after partial entry and partial connection

**A2 and C1, medium; C2, medium for individual responses.** Interpreter cleanup currently runs only on ordinary navigation. Session cleanup depends on successful remote logout. For example, websocket close followed by a logout 500 leaves a registered session that cannot be removed on retry because websocket disconnect now fails first.

Use explicit async lifetimes: each acquired resource gets a cleanup action immediately, local close is idempotent, and remote logout is a separately reportable operation. Apply the same principle at three distinct scopes: interpreter subscriptions, session transports, and HTTP response/stream ownership. A single `finally` in BaseInterpreter cannot fix the other two scopes.

Evidence: [interpreter lifecycle](../../consortium/client/repl_interface/base_interpreter.py), lines 261-354 and 461-486; [session lifecycle](../../consortium/client/client_session.py), lines 48-80; [REST lifetime](../../consortium/client/client_rest_api.py), lines 93-163 and 900-934; [A](findings/A-repl-machinery.md), [C](findings/C-session-transport.md).

### 3. Shared runtime identity (A1 implemented)

The original medium finding described typed Pydantic deque validation constructing a new
queue per context. Consuming or extending that queue did not update Client's queue, so
navigation could lose queued work or replay entries from the unchanged original.

Current dataclasses retain the explicitly supplied aliases and queue by reference.
`default_factory` creates fresh containers only when no value is supplied, keeping
default contexts and interpreter-local `commands_info` independent. Command contexts
retain the interpreter-context identity, and navigation signals retain selected resource
dictionaries. Configuration inputs still use Pydantic validation at the loading boundary.

Evidence: [context models](../../consortium/client/models/interpreter_context_models.py),
[command contexts](../../consortium/client/models/context_models.py),
[identity regression tests](../../tests/client_tests/test_interpreter_contexts.py) and
[A1 details](findings/A-repl-machinery.md). A separate shared runtime wrapper or service
injection can be considered independently; neither is necessary to preserve these references.

### 4. Make registration own invocation names and metadata

**A4 and B3, medium.** BaseCommand constructs a temporary instance during class definition to obtain help text, enforcing an undocumented parameterless-constructor contract. Dynamic capability registration then mutates existing command instances shared through imported command lists. Dispatch keys, help metadata and argparse usage names can disagree.

Derive metadata from the actual registered instance. Add a small interpreter-local binding that owns the effective invocation name, and update dispatch/help/completion through one registration operation. Keep command declarations stable across interpreters. This permits explicit constructor dependencies and local collision handling without a plugin registry.

Evidence: [BaseCommand](../../consortium/client/repl_interface/base_command.py), lines 28-52; [capability registration](../../consortium/client/interpreters/interact_agent_interpreter.py), lines 84-130; [A4](findings/A-repl-machinery.md), [B3](findings/B-interpreter-events.md). Existing command constructor behavior and the capability factory were excluded.

### 5. Move completion data into an explicit provider

**A3, B4 and B5.** Every connected interpreter entry fetches three resource collections before offering a prompt. Snapshot-before-subscribe ordering loses changes, and duplicated cache wiring has already drifted: the interaction interpreter initializes agent IDs but never subscribes to their registration/deletion events.

Let a session-associated provider own cache initialization, subscriptions and reconciliation. Interpreters request the resolutions they need. Handle completion-fetch errors as presentation failures so unrelated commands remain usable. Preserve previous or empty results and report the problem. Buffer/reconcile changes during initialization; do not imply that moving the same ordering into a helper makes it atomic.

Evidence: [base resource completion initialization](../../consortium/client/repl_interface/base_interpreter.py), lines 408-473; [interaction event map](../../consortium/client/interpreters/interact_agent_interpreter.py), lines 201-219; [A3](findings/A-repl-machinery.md), [B4-B5](findings/B-interpreter-events.md).

### 6. Make parsing and transport failures obey explicit contracts

**A5-A6 implemented; B6 and C3 open.** Execution and built-in completion now use shared
token rules, preserve empty arguments and quote-aware paths, and delegate declared custom
completers. The new regression tests have not been run. Composite option conversion still
applies value types to string identifiers. At the REST boundary, malformed responses can
become None, KeyError or TypeError instead of a useful client error.

Remaining work: keep scalar conversion shared, but give dictionary keys, values and toggle
choice names distinct roles. Normalize transport/protocol failures in the REST helpers
while preserving cancellation and error causes. These are independent bounded improvements.

Evidence: [A5-A6](findings/A-repl-machinery.md), [B6](findings/B-interpreter-events.md), [C3](findings/C-session-transport.md).

## Proposed responsibility boundaries

| Owner | Responsibility | Existing code to evolve |
| --- | --- | --- |
| Client | Shared runtime identity, navigation and session selection | Client, contexts, explicit service construction |
| ClientSession | Transport acquisition, receiver lifetime, local cleanup and terminal failure | ClientSession, REST and websocket APIs |
| Interpreter | Prompt, selected-resource view, command dispatch and scoped UI subscriptions | BaseInterpreter and concrete interpreters |
| Local command binding | Invocation name, command instance and consistent help/completion metadata | Base registration and dynamic capability registration |
| Completion provider | Snapshot, event reconciliation and available ID sets | Repeated interpreter cache setup/handlers |
| Transport boundary | Decode responses, classify errors, release responses and redact diagnostics | Shared REST/websocket helpers |

Retain typed navigation signals, declarative autocomplete sentinels, handler maps and thin REST endpoint methods. The explicit Client navigation match is reasonable for the current number of interpreters. Correct shared state and lifecycle first; more inheritance, a generalized event framework or generated API clients are not prerequisites.

## Suggested implementation order

1. **Restore lifecycle guarantees:** B2/B1, A2 and C1/C2. Establish the session-owned receiver and idempotent cleanup together; preserve callback ordering where cache handlers rely on it.
2. **Preserve the completed A1 fix:** retain queue/alias identity through future navigation changes. Service injection remains a separate design improvement.
3. **Unify registration:** A4/B3. Generate metadata from real instances and make collision handling local.
4. **Consolidate completion state:** A3/B4/B5. Keep provider activation explicit and avoid making optional presentation data an entry requirement.
5. **Tighten boundary contracts:** B6/B7 and C3. Fix role-specific conversion and callback membership checks, and normalize protocol failures. A5/A6 implementation is complete with regression execution pending.
6. **Apply the independent diagnostic fix promptly:** C4 redacts password representations and authentication responses. DEBUG connection logging currently includes freshly minted websocket tickets.

Remaining acceptance scenarios include cleanup after each acquisition failure; a callback
failure followed by navigation; an event arriving before a subscription acknowledgment;
a capability collision followed by entering another interpreter; and an early-closed
download. A1 now has focused identity tests; a complete queued-input navigation scenario
would be broader coverage. No acceptance checks were executed during this reconciliation.

## Complete finding index

| ID | Severity | Finding |
| --- | --- | --- |
| [B2](findings/B-interpreter-events.md) | High | Receiver failure leaves pending operations waiting indefinitely |
| [A1](findings/A-repl-machinery.md) | Medium | **Implemented:** dataclass contexts preserve shared queue/alias identity |
| [A2](findings/A-repl-machinery.md) | Medium | Teardown is not guaranteed across partial entry/failure |
| [A3](findings/A-repl-machinery.md) | Medium | Completion fetches gate entry and errors lose their cause |
| [A4](findings/A-repl-machinery.md) | Medium | Class definition constructs temporary commands for metadata |
| [A5](findings/A-repl-machinery.md) | Medium | **Implemented, unverified:** shared token grammar and argument preservation |
| [B1](findings/B-interpreter-events.md) | Medium | Direct receive path treats events as action responses |
| [B3](findings/B-interpreter-events.md) | Medium | Capability collisions mutate shared commands and split metadata |
| [B4](findings/B-interpreter-events.md) | Medium | Snapshot/subscription gaps lose completion updates |
| [B6](findings/B-interpreter-events.md) | Medium | Composite conversion applies value types to identifiers |
| [C1](findings/C-session-transport.md) | Medium | Acquisition/release lacks general rollback and local close |
| [C2](findings/C-session-transport.md) | Medium | Responses lack deterministic early-exit release |
| [C3](findings/C-session-transport.md) | Medium | REST errors have inconsistent shapes and recovery behavior |
| [C4](findings/C-session-transport.md) | Medium | Generic diagnostics serialize credentials |
| [A6](findings/A-repl-machinery.md) | Low | **Implemented, unverified:** declared custom completers receive remaining input |
| [B5](findings/B-interpreter-events.md) | Low | Interaction cache omits agent lifecycle events |
| [B7](findings/B-interpreter-events.md) | Low | Invalid callback removal can remove the sole real subscriber |

All entries other than A1, A5 and A6 remain open. Findings are distinct by broken contract: receiver supervision differs from interpreter cleanup; whole-session cleanup differs from response cleanup; optional-fetch availability differs from snapshot consistency. Their proposed fixes intentionally converge on a smaller number of ownership changes.

The [manifest](MANIFEST.md) contains the scope/checklist and resume procedure; [progress.json](progress.json) records the exact file inventory and completion state.
