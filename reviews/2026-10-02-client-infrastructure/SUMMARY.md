# Client infrastructure review

Completed 2026-10-02 at commit `149f5f88a76327a6566a3f132c029277d7fff57e`.

The largest maintainability improvement is to make ownership explicit: Client owns shared runtime state, ClientSession owns transports, and each interpreter owns a temporary view plus scoped subscriptions. The current boundaries divide those responsibilities across constructors, lifecycle hooks, global objects and mutable command lists. The findings below show where that division already causes lost state, inconsistent command metadata and stalled navigation.

## Coverage and findings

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

### 3. Separate shared runtime identity from validated interpreter data

**A1, medium.** Client repeatedly builds Pydantic interpreter contexts from its resource-command deque. Typed deque validation constructs a new deque. An interpreter consumes its own copy, so queued work does not reliably survive switching to a newly constructed context.

Create one plain runtime object containing aliases, queued input and explicitly supplied application services. Pass that object's identity through navigation. Keep the selected agent/template and interpreter-specific metadata separate. Pydantic remains useful for external data; shared mutable runtime objects need a clear identity contract.

Evidence: [context construction](../../consortium/client/client.py), lines 180-267; [context models](../../consortium/client/models/interpreter_context_models.py), lines 9-20; [A1 details](findings/A-repl-machinery.md). Alias-copy behavior was not independently established; the deque is sufficient to demonstrate this defect.

### 4. Make registration own invocation names and metadata

**A4 and B3, medium.** BaseCommand constructs a temporary instance during class definition to obtain help text, enforcing an undocumented parameterless-constructor contract. Dynamic capability registration then mutates existing command instances shared through imported command lists. Dispatch keys, help metadata and argparse usage names can disagree.

Derive metadata from the actual registered instance. Add a small interpreter-local binding that owns the effective invocation name, and update dispatch/help/completion through one registration operation. Keep command declarations stable across interpreters. This permits explicit constructor dependencies and local collision handling without a plugin registry.

Evidence: [BaseCommand](../../consortium/client/repl_interface/base_command.py), lines 28-52; [capability registration](../../consortium/client/interpreters/interact_agent_interpreter.py), lines 84-130; [A4](findings/A-repl-machinery.md), [B3](findings/B-interpreter-events.md). Existing command constructor behavior and the capability factory were excluded.

### 5. Move completion data into an explicit provider

**A3, B4 and B5.** Every connected interpreter entry fetches three resource collections before offering a prompt. Snapshot-before-subscribe ordering loses changes, and duplicated cache wiring has already drifted: the interaction interpreter initializes agent IDs but never subscribes to their registration/deletion events.

Let a session-associated provider own cache initialization, subscriptions and reconciliation. Interpreters request the resolutions they need. Handle completion-fetch errors as presentation failures so unrelated commands remain usable. Preserve previous or empty results and report the problem. Buffer/reconcile changes during initialization; do not imply that moving the same ordering into a helper makes it atomic.

Evidence: [base resource completion initialization](../../consortium/client/repl_interface/base_interpreter.py), lines 408-473; [interaction event map](../../consortium/client/interpreters/interact_agent_interpreter.py), lines 201-219; [A3](findings/A-repl-machinery.md), [B4-B5](findings/B-interpreter-events.md).

### 6. Make parsing and transport failures obey explicit contracts

**A5-A6, B6 and C3.** Execution, completion traversal and path completion use different token rules. Quoted empty arguments disappear, and declared custom completers are bypassed. Composite option conversion applies value types to string identifiers. At the REST boundary, malformed responses can become None, KeyError or TypeError instead of a useful client error.

Use one token representation with spans and incomplete-input state for input/completion. Keep scalar conversion shared, but give dictionary keys, values and toggle choice names distinct roles. Normalize transport/protocol failures in the REST helpers while preserving cancellation and error causes. These are independent bounded improvements after ownership is settled.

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
2. **Correct runtime state:** A1. Pass one runtime object and inject the session service through the existing composition root.
3. **Unify registration:** A4/B3. Generate metadata from real instances and make collision handling local.
4. **Consolidate completion state:** A3/B4/B5. Keep provider activation explicit and avoid making optional presentation data an entry requirement.
5. **Tighten boundary contracts:** A5/A6, B6/B7 and C3. Unify token rules, fix role-specific conversion and callback membership checks, and normalize protocol failures.
6. **Apply the independent diagnostic fix promptly:** C4 redacts password representations and authentication responses. DEBUG connection logging currently includes freshly minted websocket tickets.

Useful acceptance scenarios for a later implementation are: queued input surviving navigation; cleanup after each acquisition failure; a callback failure followed by navigation; an event arriving before a subscription acknowledgment; a capability collision followed by entering another interpreter; and an early-closed download. These are proposed checks, not tests executed during this review.

## Complete finding index

| ID | Severity | Finding |
| --- | --- | --- |
| [B2](findings/B-interpreter-events.md) | High | Receiver failure leaves pending operations waiting indefinitely |
| [A1](findings/A-repl-machinery.md) | Medium | Validated contexts copy intended shared queue state |
| [A2](findings/A-repl-machinery.md) | Medium | Teardown is not guaranteed across partial entry/failure |
| [A3](findings/A-repl-machinery.md) | Medium | Completion fetches gate entry and errors lose their cause |
| [A4](findings/A-repl-machinery.md) | Medium | Class definition constructs temporary commands for metadata |
| [A5](findings/A-repl-machinery.md) | Medium | Input/completion grammars disagree and argument content is lost |
| [B1](findings/B-interpreter-events.md) | Medium | Direct receive path treats events as action responses |
| [B3](findings/B-interpreter-events.md) | Medium | Capability collisions mutate shared commands and split metadata |
| [B4](findings/B-interpreter-events.md) | Medium | Snapshot/subscription gaps lose completion updates |
| [B6](findings/B-interpreter-events.md) | Medium | Composite conversion applies value types to identifiers |
| [C1](findings/C-session-transport.md) | Medium | Acquisition/release lacks general rollback and local close |
| [C2](findings/C-session-transport.md) | Medium | Responses lack deterministic early-exit release |
| [C3](findings/C-session-transport.md) | Medium | REST errors have inconsistent shapes and recovery behavior |
| [C4](findings/C-session-transport.md) | Medium | Generic diagnostics serialize credentials |
| [A6](findings/A-repl-machinery.md) | Low | Declared custom completers are bypassed |
| [B5](findings/B-interpreter-events.md) | Low | Interaction cache omits agent lifecycle events |
| [B7](findings/B-interpreter-events.md) | Low | Invalid callback removal can remove the sole real subscriber |

Findings are distinct by broken contract: receiver supervision differs from interpreter cleanup; whole-session cleanup differs from response cleanup; optional-fetch availability differs from snapshot consistency. Their proposed fixes intentionally converge on a smaller number of ownership changes.

The [manifest](MANIFEST.md) contains the scope/checklist and resume procedure; [progress.json](progress.json) records the exact file inventory and completion state.
