# B-interpreter-events: Interpreter wiring, event lifecycle and dynamic option machinery

Reviewed at commit 149f5f88a76327a6566a3f132c029277d7fff57e on 2026-10-02. Effort: high.

Files: exact B-interpreter-events scope in ../progress.json, 12 files and 1,932 LOC. BaseInterpreter, BaseCommand, context/metadata models, ClientSession and selected REST API declarations were inspected only to confirm scoped connections.

## Final status (2026-11-25)

The following disposition supersedes earlier status notes. See the
[final summary](../SUMMARY.md) for implementation details, regression links, the
478-test result and scoped live-server validation.

| Finding | Final disposition |
| --- | --- |
| B1 | Implemented: session-owned receiver |
| B2 | Implemented: failure supervision and callback isolation |
| B3 | Implemented: interpreter-local capability registration |
| B4 | Implemented: snapshot/event reconciliation |
| B5 | Implemented: interaction agent lifecycle updates |
| B6 | Implemented: separate identifier/value conversion |
| B7 | Implemented: callback membership validation |

## Original finding evidence (2026-10-02)

The defect descriptions, suggested fixes, line numbers and static verification limits
below describe the original reviewed snapshot. Implemented rows above are closed by the
final implementation; design suggestions below are not an additional pending work list.

### B2 [SEV: high] A failed event callback silently kills the receiver and can freeze navigation

- **File:** consortium/client/client_websockets_events_api.py:155-176, 310-319, 353-394; consortium/client/interpreters/listeners_interpreter.py:60-65, 107-118; consortium/client/interpreters/generators_interpreter.py:61-68, 99-110; consortium/client/repl_interface/base_interpreter.py:475-486.
- **Category:** error-handling
- **What:** The sole receiver awaits every application callback inline. Listener and generator callbacks perform REST requests, so ordinary REST failures escape the receiver task. There is no completion handler or `finally` to update `running`, surface the failure, or fail pending response waiters. A transport close is swallowed with the same stale state. The response queue has no terminal signal, so a caller can wait indefinitely after its only producer has ended. Slow REST refreshes also delay every control reply and unrelated event behind them.
- **Failure scenario:** While in Listeners, `LISTENER_CREATED` invokes the refresh callback and a REST listing fails. The websocket itself remains usable, but its receiver task has finished with an exception and `running` is still true. On the next navigation, the base resource teardown sends an unsubscribe and waits on the response queue. The server may acknowledge it, but no task consumes the acknowledgment, so navigation does not complete. A connection closing after a request is sent but before its reply produces the same uncompleted wait.
- **Fix:** Give receiver termination one explicit path that records the reason, updates state and fails every pending operation. Notify the session/transition owner so it can recover or leave the connection. Separate event callback execution from control-frame consumption using a managed dispatcher; preserve whatever ordering the cache handlers need, and make callback failures observable without terminating the socket reader. A listener refresh can retain its previous completion snapshot after a fetch error. No default timeout or size cap is required to solve the missing lifecycle signal.
- **Confidence / verification:** High from the inline callback await, uncaught REST errors and queue wait. This is a broad session failure, not only stale autocomplete. It is distinct from A2: adding `finally` to interpreter teardown does not revive a dead websocket receiver or complete an outstanding queue wait.

### B1 [SEV: med] Interpreter transitions switch the websocket between incompatible receive paths

- **File:** consortium/client/client_websockets_events_api.py:178-191, 203-205, 310-351, 353-383; consortium/client/interpreters/agents_interpreter.py:118-133; consortium/client/interpreters/listeners_interpreter.py:128-143; consortium/client/interpreters/generators_interpreter.py:125-140; consortium/client/interpreters/interact_agent_interpreter.py:221-238.
- **Category:** design
- **What:** Interpreter setup subscribes before starting the receiver, and teardown stops it before unsubscribing. When `running` is false, `_recv_message()` takes the next raw websocket frame and returns it without requiring a control response. Event delivery is already enabled during these periods. The background path demultiplexes events and responses, but the direct path does not. Thus the correctness of a subscription request depends on whether an unrelated event arrives first.
- **Failure scenario:** Agents subscribes to `AGENT_REGISTERED` and receives its acknowledgment. Before the next subscription's acknowledgment arrives, an agent registration event arrives. The second `_recv_message()` accepts that event as the subscription reply, drops the notification and advances setup. The real response remains pending and can be consumed by a later request. The same interleaving can happen after `stop()` during teardown, while existing subscriptions still deliver events. This needs only one foreground caller, not hypothetical concurrent commands.
- **Fix:** Make one receiver own the socket from connection until disconnection, independent of interpreter navigation. It should route control responses to pending operations and events to active listeners. Interpreters should acquire and release local subscriptions rather than start and stop the transport. Until the protocol has correlation IDs, serialize each complete send/response exchange and explicitly handle cancellation so an abandoned response cannot satisfy a later request.
- **Confidence / verification:** High from the direct receive branch and setup ordering. No server change or packet capture was needed to establish that any event arriving before the expected response is accepted as that response. Frequency depends on event traffic.

### B3 [SEV: med] Capability collision handling mutates shared commands and splits registry metadata

- **File:** consortium/client/interpreters/interact_agent_interpreter.py:65-79, 84-130; consortium/client/interpreters/agents_interpreter.py:26-28; consortium/client/repl_interface/base_interpreter.py:65, 83-93; consortium/client/repl_interface/base_command.py:28-35; consortium/client/models/interpreter_context_models.py:12-14.
- **Category:** design
- **What:** Capability registration resolves a collision by renaming the existing command object. Most existing commands are references obtained from imported command lists; BaseInterpreter creates a new dictionary but does not copy the objects. Changing `conflicted_command.name` therefore mutates an object reused by other interpreters. The rename updates only `self.commands`: existing `commands_info` remains under the old name, the capability then overwrites that entry with a command object rather than the declared `CommandInfo`, and the renamed command's argparse `prog` remains its original name.
- **Failure scenario:** Enter an agent whose capability name matches a shared registered core command. That command is moved to a suffixed key and its shared instance is renamed. A later interpreter built from the same imported list sees the altered name even though it has no such capability collision. In the current interpreter, the renamed command has no corresponding suffixed metadata entry and its usage text still names the original command. These inconsistencies are established without assuming how the excluded help implementation renders them.
- **Fix:** Introduce a small interpreter-local registration operation that owns the effective invocation name and derives help/completion metadata from the same binding. Preserve the command instance's identity and metadata. Prefer assigning a local name to the incoming capability, or represent an existing command's local alias in the binding if preserving capability names is intentional. Register, rename and remove through that operation; do not mutate public dictionaries independently. Reconcile this with A4's move to instance-derived metadata.
- **Confidence / verification:** High for shared reference mutation, stale registry metadata and parser naming. The excluded capability factory was not read, so this finding is conditional on a capability producing a name collision, which the reviewed method explicitly supports.

### B4 [SEV: med] Completion snapshots and subscriptions have two gaps that permanently lose updates

- **File:** consortium/client/interpreters/agents_interpreter.py:60-69, 135-139; consortium/client/interpreters/listeners_interpreter.py:145-154; consortium/client/interpreters/generators_interpreter.py:154-163; consortium/client/interpreters/interact_agent_interpreter.py:141-148, 240-243; consortium/client/client_websockets_events_api.py:183-191, 375-383; consortium/client/repl_interface/base_interpreter.py:408-421, 461-473.
- **Category:** design
- **What:** Interpreters fetch their completion snapshots before subscribing to changes. Updates between the snapshot and subscription are never observed. Even after the wire subscription succeeds, `subscribe_to_event()` waits for the response before installing the first local handler. When the receiver is running, it can process an immediately available event after queueing the acknowledgment but before the subscribing coroutine resumes; it discards that event because no local handler exists yet. The base resource subscriptions use this running-receiver path in every connected interpreter.
- **Failure scenario:** An agent or task is created after the initial list was returned but before its event subscription is installed. It remains absent from completion throughout the interpreter visit because those handlers only apply subsequent deltas. Similarly, an asset creation frame arriving immediately behind its subscription acknowledgment can be discarded locally even though the server delivered it. Per-prompt completion rebuilds reuse the stale dictionaries and do not repair the missing ID.
- **Fix:** Define snapshot plus subscription as one cache initialization operation. Install a local handler before awaiting acknowledgment, with rollback on rejection, and buffer updates while establishing the initial snapshot. Apply the snapshot and reconcile buffered changes before publishing the cache. Reuse the operation across ID collections; a session-owned completion provider can avoid repeating this process on every navigation. If exact ordering cannot be guaranteed by the API, make reconciliation explicit rather than promising an atomic snapshot.
- **Confidence / verification:** High for the snapshot-before-subscribe gap. High for the missing local handler window; its occurrence depends on receiver scheduling and already buffered frames. This concerns cache correctness, separate from A3's unconditional-fetch availability issue and B1's direct receive demultiplexing issue.

### B6 [SEV: med] Composite option conversion applies value typing to keys and choice names

- **File:** consortium/client/utils/options_utils.py:221-267, 287-355, 375-435.
- **Category:** design
- **What:** The shared scalar precedence helper is reused for structurally different parts of composite values. Dictionary keys inherit both the option's value type and the user value-type flag, then are rejected unless that inherited type is `str`. Toggleable choice names likewise inherit a flag intended to parse the leading toggle boolean. The mechanism cannot express the distinction between a value's conversion rule and the fixed string type of its identifier.
- **Failure scenario:** Convert a dictionary option with `value_type="int"` using `value_strings=["http", "80"]` and no flag. The key `http` inherits `int` and is rejected before the integer value is parsed. It works only if the user explicitly annotates each key as `:str`. For a toggleable option with ordinary string choices, `value_strings=["true"]` and `value_type_flag="bool"` correctly parses the requested toggle, then propagates `bool` to every automatically expanded choice name and rejects them. These examples exercise the public utility contract directly; command argument parsing was not reviewed.
- **Fix:** Give composite conversion explicit roles. Keys and choice identifiers remain strings, optionally rejecting an explicitly non-string annotation; schema/default value types and value-type flags apply only to actual values or the leading toggle boolean. Share the lexical annotation and scalar conversion functions, but keep role-specific type selection small and explicit. Preserve the existing ability to override value types.
- **Confidence / verification:** High from static branch tracing. Existing template inventories and excluded command callers were not inspected, so the prevalence of integer dictionaries and flag-based toggle calls is unknown.

### B5 [SEV: low] The agent interaction completion cache omits the events that maintain agent IDs

- **File:** consortium/client/interpreters/interact_agent_interpreter.py:132-146, 201-219; consortium/client/interpreters/agents_interpreter.py:87-115.
- **Category:** design
- **What:** InteractAgentInterpreter exposes an `AGENT_ID` completion resolution and fetches all agent IDs, but its subscription map includes neither `AGENT_REGISTERED` nor `AGENT_DELETED`. Its registration handler is defined but never registered, and it has no deletion handler. The corresponding Agents interpreter maintains both. This is a concrete drift between two copies of the same cache machinery.
- **Failure scenario:** Stay in one agent's interaction context while another operator registers or deletes an agent. The agent ID completion set never updates for that change, despite the interpreter having a running events connection and other live completion updates.
- **Fix:** Share an agent/task ID provider between the two interpreters, with its required subscriptions defined beside the state it maintains. Keep current-agent task output as an interaction-specific listener. As a small immediate correction, wire both registration and deletion events into this interpreter's cache.
- **Confidence / verification:** High from the complete subscription map. No claim is made about which excluded commands consume these completions; the interpreter explicitly advertises and initializes the resolution.

### B7 [SEV: low] Removing an unregistered callback can unsubscribe a different callback

- **File:** consortium/client/client_websockets_events_api.py:193-210; consortium/client/exceptions/websockets_api_exceptions.py:97-102.
- **Category:** error-handling
- **What:** `unsubscribe_from_event()` checks whether the event has exactly one handler before checking whether the requested handler is registered. With one real subscriber, any non-None callback causes the whole wire subscription and handler entry to be removed. With two subscribers, the same invalid callback correctly raises `EventHandlerNotSubscribedError`. The removal contract therefore changes with subscriber count.
- **Failure scenario:** Two infrastructure consumers use the same event API and one calls cleanup with a callback it never registered, while the other is the sole actual subscriber. The cleanup silently removes the other consumer's subscription. This does not depend on operator ownership or authorization; it is local callback lifecycle bookkeeping.
- **Fix:** Validate membership for every non-None callback before deciding whether removing it requires a wire unsubscribe. Returning an opaque local subscription handle or cleanup callback can later make registration and release symmetric without making callers reconstruct handler identity.
- **Confidence / verification:** High from branch ordering. No currently mispaired command caller is asserted; this is a bounded infrastructure API defect.

## Original design notes (historical)

- **Keep declarative handler maps, consolidate ownership.** `_get_event_handlers()` is already a useful source of subscription declarations. The repeated start/stop/subscribe/unsubscribe wrappers in Agents, Generators, Listeners and Interact show that transport lifecycle belongs below the interpreter layer. A connection-owned receiver plus a scoped subscription collection addresses B1/B2 and composes with A2's cleanup guarantee. There is no need for another interpreter inheritance layer.
- **Separate the completion provider from presentation.** Listener and generator handlers refetch two entire collections for every create/remove event, then rebuild completion, while Agents applies deltas (`listeners_interpreter.py:107-118`, `generators_interpreter.py:99-110`, `agents_interpreter.py:71-105`). An explicit provider can choose delta updates or a coalesced refresh according to event data, own snapshot reconciliation, and expose read-only IDs. Entry banners and selected-resource output remain interpreter responsibilities. Template interpreters currently inherit a whole collection interpreter and override its listing function with a no-op (`use_agent_template_interpreter.py:26,68-76`, `use_listener_template_interpreter.py:26,68-76`); a shared provider would remove that inheritance pressure incrementally.
- **Use one protocol decoding boundary.** The websocket file declares action/event schemas at lines 54-75, but the receiver validates only the generic schema at lines 363-365, which does not require `type`; the direct path validates neither. Consolidate decoding with the single receiver and validate success/error variants actually expected by the API. Translate failures into the termination signal described in B2. Do not simply enable the existing action schema: `_recv_message()` accesses an `errors` field on unsuccessful responses at lines 331-340, while that schema forbids extra properties.
- **Keep conversion separate from rendering.** `options_utils.py` already centralizes scalar parsing, which is useful. Its conversion functions also print warnings claiming a value was set before the conversion has returned (`112-123`, `148-161`, `270-284`). A later list/dictionary value can still fail. Return conversion diagnostics alongside the value or accept an optional warning sink, letting the caller decide when to show them. This is a bounded design improvement rather than an asserted persistence bug in excluded commands.
- **Avoid a registry framework.** A small local command binding map with one registration method is enough for B3. Keep existing declarative command lists and typed interpreter signals; do not replace this closed set with plugin discovery. Subscription handles, command bindings and cache providers should each own one existing invariant, not introduce mandatory quotas, ownership checks or configuration systems.

## Original review notes (2026-10-02)

All 12 scoped files were read. No files under consortium/client/commands were read, including registration modules and the capability factory. Domain utility implementations, server implementation and templates were deferred. Imports naming excluded modules were read only as part of allowed infrastructure. Existing A findings were cross-referenced rather than repeated.

Static review only. No tests, lint, runtime probes, network requests, dependency installation, application edits or git commits were performed. Counts: high 1, med 4, low 2.
