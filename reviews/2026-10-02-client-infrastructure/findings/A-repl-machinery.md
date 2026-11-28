# A-repl-machinery: Command contracts, input pipeline, REPL lifecycle and navigation

Reviewed at commit 149f5f88a76327a6566a3f132c029277d7fff57e on 2026-10-02. Effort: high.

Files: exact A-repl-machinery scope in ../progress.json, 15 files and 1,392 LOC. HomeInterpreter, AgentsInterpreter and ClientSession were inspected only to confirm lifecycle connections. Project-local Pydantic implementation was inspected to verify deque validation semantics without execution.

## Final status (2026-11-25)

The following disposition supersedes earlier status notes. See the
[final summary](../SUMMARY.md) for implementation details, regression links, the
478-test result and scoped live-server validation.

| Finding | Final disposition |
| --- | --- |
| A1 | Implemented: shared dataclass context identity |
| A2 | Implemented: cleanup after partial entry and abnormal exit |
| A3 | Implemented: optional background completion views |
| A4 | Implemented: metadata from registered instances |
| A5 | Implemented: shared execution/completion scanner |
| A6 | Implemented: explicit custom completer delegation |

## Original finding evidence (2026-10-02)

The defect descriptions, suggested fixes, line numbers and static verification limits
below describe the original reviewed snapshot. Implemented rows above are closed by the
final implementation; design suggestions below are not an additional pending work list.

### A1 [SEV: med] Shared execution state is reconstructed as interpreter-local validated containers

**Status: implemented, reconciled 2026-11-19 at `166ea518`.** Interpreter contexts and
navigation signals became dataclasses in `8fa8b6b3`; command contexts followed in
`799c2a9b`. Client passes its aliases and queue into each context, and those objects now
retain identity rather than being validated into new containers. Omitted fields receive
fresh defaults through `default_factory`, so `commands_info` stays interpreter-local.

`tests/client_tests/test_interpreter_contexts.py` (added in `9949e75e`) covers shared
queue/alias references, fresh defaults and selected-resource identity across signals and
contexts. `test_command_dispatch.py` covers identity through connected/disconnected
dispatch. These focused tests pass in the final client suite recorded in SUMMARY.md. The
separate live headless navigation run is recorded there as well. The original evidence
below is historical. A separate runtime wrapper/service injection remains an optional
design improvement, not a requirement to close this defect.

- **File:** consortium/client/client.py:68-76, 180-198, 210-267; consortium/client/models/interpreter_context_models.py:9-20; consortium/client/repl_interface/base_interpreter.py:112-122.
- **Category:** design
- **What:** Client owns a resource command deque, but each navigation target receives a newly constructed Pydantic context containing that deque. The typed `deque[str]` field is validated into a new deque. The interpreter consumes its context's deque, while later navigation reconstructs the next context from Client's original deque. Consequently these objects do not implement the shared queue described by the context contract. The architecture also mixes client-wide aliases, queued input, interpreter-local help metadata and domain selection in one inheritance hierarchy, obscuring which identity must survive navigation.
- **Failure scenario:** Add several entries to the active context's resource queue and let its first entry switch interpreters. The remaining entries belong to the old context and are unavailable in the next interpreter, which receives a copy of Client's separate queue. Conversely, if Client's original deque contains entries, consuming a context copy never drains the original, so constructing another context can repeat those entries. These are infrastructure scenarios; the excluded resource command implementation was not examined.
- **Fix:** Create one explicitly shared runtime state object owned by Client, containing the queue and aliases, and pass its identity through each interpreter context. A plain dataclass or ordinary class is sufficient. Keep selection data and command metadata local to each interpreter. Avoid solving the issue by duplicating copy-back logic across navigation branches.
- **Confidence / verification:** High for deque identity loss, verified statically against `.venv/Lib/site-packages/pydantic/_internal/_generate_schema.py:573-592` and `_validators.py:415-416`: typed deque validation invokes a wrapper that constructs a fresh `collections.deque`. This dependency evidence is environment-local rather than part of the reviewed commit. Alias mapping identity was not independently verified and is not needed for this finding. No runtime probe was run.

### A2 [SEV: med] Interpreter teardown is a successful-navigation branch rather than a lifecycle guarantee

- **File:** consortium/client/repl_interface/base_interpreter.py:261-286, 292-354, 461-486; consortium/client/interpreters/home_interpreter.py:31-35; consortium/client/interpreters/agents_interpreter.py:118-146.
- **Category:** error-handling
- **What:** `_exit()` runs only when dispatch returns an ordinary non-continue signal. Exceptions from `_enter()`, cancellation and other abnormal exits do not pass through it. Connected entry first runs the subclass hook, which can start a websocket loop and install handlers, and only then initializes resource completions. Partial entry therefore already owns resources that need cleanup. Teardown itself also lacks composition guarantees: failure while removing the base resource subscriptions skips the subclass exit hook. A REST error during teardown is caught by the command-loop handler, which may continue running the partly dismantled interpreter.
- **Failure scenario:** Home starts its websocket loop, then the resource snapshot fetch fails. Entry unwinds with the loop still active. On normal navigation, if base resource unsubscription succeeds but a subclass teardown request fails with a non-401 REST error, the loop catches the error and prompts again despite teardown having started. Cancellation also bypasses the ordinary return path entirely.
- **Fix:** Give `run()` a single lifecycle boundary with cleanup in `finally`, and make cleanup safe after partial entry. Track successfully acquired subscriptions/tasks individually, or use an async exit stack. Ensure base and subclass cleanup both get an opportunity to run even if one fails. Keep command error recovery inside the running phase; entry and exit failures should return or raise to the Client transition owner rather than resume the command loop.
- **Confidence / verification:** High from the control flow and concrete Home/Agents hooks. Session removal explicitly disconnects on some error paths, so this is not a claim that every exceptional path leaks a connection. The missing guarantee remains for partial entry, cancellation and partial teardown.

### A3 [SEV: med] Optional completion data controls interpreter availability, and entry errors lose their cause

**Status: implemented and tested, finalized 2026-11-25.** C3 first preserved entry error reporting;
the completion-state branch subsequently moved optional REST snapshots into scoped
background views. Fetch failures retain prior or empty data and no longer gate entry.

- **File:** consortium/client/repl_interface/base_interpreter.py:323-359, 408-421, 461-473; consortium/client/client.py:200-203, 299-316.
- **Category:** error-handling
- **What:** Every connected interpreter entry synchronously fetches all assets, artifacts and payloads before presenting the prompt. A completion feature therefore becomes a dependency of every interpreter, including Home and workflows unrelated to those collections. The outer `RestAPIOperationError` handler handles only 401; any other REST status from entry is swallowed, followed by the generic "REPL loop broke out" assertion. Client's session-switch handler expects a `RestAPIOperationError`, so this assertion also bypasses the existing recovery path and hides the useful server error.
- **Failure scenario:** A resource listing returns a handled API error, such as 403 for a role that cannot list that resource or 500 from a failing endpoint. Entering an otherwise usable interpreter aborts with an assertion instead of presenting a prompt or reporting the original REST error. The 403 example is conditional on the server's permissions; no server policy review was performed in this chunk.
- **Fix:** At minimum, re-raise non-401 entry REST errors and let the transition owner report them and select a valid destination. Treat completion population as optional presentation work: retain an empty/previous snapshot when its fetch fails, reporting the problem without disabling unrelated commands. Consider moving shared resource snapshots to a session-owned provider to avoid three full collection fetches on every interpreter transition. Keep actual command authorization at the server boundary.
- **Confidence / verification:** High for unconditional fetches, swallowed non-401 errors and the resulting assertion. Fetches occur on interpreter entry; per-prompt `_loop()` rebuilds completions locally and does not itself refetch these collections.

### A4 [SEV: med] Defining a command executes its constructor merely to discover help metadata

- **File:** consortium/client/repl_interface/base_command.py:28-52; consortium/client/repl_interface/base_interpreter.py:65, 83-93.
- **Category:** design
- **What:** `BaseCommand.__init_subclass__()` calls `cls()` to generate a class-level summary. This creates a hidden requirement that every concrete command have a parameterless, side-effect-free constructor, and runs parser configuration during class definition. The temporary object is discarded; the real registered instance constructs its parser again. Help metadata then comes from the temporary instance while execution uses the registered instance. This makes dependency injection and runtime-configured commands unnecessarily difficult.
- **Failure scenario:** Refactoring a command to require a service or settings object in its constructor causes class definition to fail before the composition root can supply that dependency. A constructor that allocates state or varies its parser by injected configuration also runs at an unexpected time, and its class-level summary can disagree with the instance being dispatched. These are extension-contract failures established by the base class; no existing command constructor was audited.
- **Fix:** Derive `CommandInfo` from the already registered instance and its configured parser, either through a read-only property or during interpreter registration. Reserve class-definition processing for pure declaration validation/normalization. This removes the extra construction and allows ordinary explicit constructor injection without introducing a factory framework.
- **Confidence / verification:** High for the implicit constructor contract and duplicate parser construction. Existing command-specific side effects are intentionally not claimed.

### A5 [SEV: med] The input layer has incompatible token rules and silently loses valid argument content

**Status: implemented in `14070dd4`, 2026-11-19; regression-tested with C3.**
Execution and completion now share `scan_tokens`, which retains decoded values, source
spans and unfinished quote state. Empty quoted tokens are preserved. Only unquoted space,
tab, newline and carriage return separate tokens; other whitespace is literal. Single
quotes are fully literal. Unquoted backslashes escape those four separators, either quote
or another backslash; double-quoted backslashes escape only double quotes or backslashes.
Other backslashes and a terminal lone backslash are literal. `\n` and `\t` never become
control characters. This is an intentional grammar correction: `\\` still becomes `\`
outside single quotes, so single-quote UNC paths to preserve them exactly as typed.
Execution still rejects unfinished quotes for the existing multiline prompt, while
completion can inspect the unfinished token. Parsing now trusts the scanned token list
instead of discarding Unicode-whitespace-only input through a separate strip check.

Completion traverses decoded tokens and uses the full current argument for path lookup.
Built-in suggestions are re-encoded so whitespace, quotes and backslashes survive the
execution lexer; an existing open quote stays open and text after the cursor is retained.
Single-quoted suggestions preserve backslashes and insert apostrophes by closing the
quote, escaping the apostrophe outside it, and reopening it. Completion and custom-provider
remainder trimming use the same explicit separator set as execution.
Central argparse handling from `dev` remains unchanged.

Added `test_lexer.py`, quoted/escaped completion coverage in `test_custom_completer.py`,
and alias-to-dispatch argument-preservation cases in `test_command_dispatch.py`.
Tests and lint pass in the client validation recorded in SUMMARY.md. The original finding below is historical.

- **File:** consortium/client/repl_interface/lexer.py:22-50; consortium/client/repl_interface/custom_completer.py:22-49, 59-68; consortium/client/repl_interface/base_interpreter.py:129-169.
- **Category:** design
- **What:** Execution uses a custom quote/escape lexer, completion traversal uses `split()`, and path completion extracts text after the last literal space. These are three different definitions of a token. The execution lexer also tracks `token_start_index` but emits tokens only when `token_buffer` is nonempty, so a quoted empty argument disappears. A terminal backslash sets the escape flag and is silently dropped at end of input. This forces callers and users to work around parsing details outside their own responsibilities.
- **Failure scenario:** The input `example "" value` is parsed with just one argument, `value`, so commands cannot distinguish an explicitly empty value from a missing value. Completing a path such as `example "My Folder/fi` supplies only `Folder/fi` to the path completer; it cannot identify the intended directory from the quoted argument. The latter is acknowledged as a naive split in the source but is active infrastructure behavior.
- **Fix:** Define the client token grammar once and expose token spans plus quote/escape state to both dispatch and completion. Allow an incomplete-input mode for completion and multiline prompting. Emit an argument when a token was started even if its decoded value is empty; make terminal-escape behavior explicit rather than silently dropping content. Preserve the established escape convention until an intentional compatibility decision is made, especially for Windows paths.
- **Confidence / verification:** High from direct branch tracing of the examples. No command implementation or filesystem completion probe was used. This is not a recommendation to substitute a POSIX shell parser without evaluating Windows behavior.

### A6 [SEV: low] Declared custom completers are normalized successfully but bypassed at dispatch

**Status: implemented in `14070dd4`, 2026-11-19; regression-tested with C3.**
Traversal now distinguishes dictionary branches, explicit `Completer` leaves and the
fallback path provider. A custom provider receives the remaining raw document with its
cursor and trailing text intact; its completion objects and metadata are forwarded.
Both synchronous and asynchronous providers are delegated, and closing the outer async
iterator closes the delegated iterator. Declared providers can complete while typing;
fallback filesystem completion remains Tab-triggered. Resolved-tree and normalization
return annotations now include `Completer`.

`test_custom_completer.py` covers direct/nested providers, runtime sentinel expansion,
cursor offsets, metadata preservation, async delegation/closure and fallback behavior.
Tests and lint pass in the client validation recorded in SUMMARY.md. The original finding below is historical.

- **File:** consortium/client/repl_interface/autocompletes.py:30-44, 58-61, 103-108; consortium/client/repl_interface/custom_completer.py:29-57, 66-68.
- **Category:** design
- **What:** `AutocompleteSpec` explicitly supports a `Completer` leaf that takes over from that point. Normalization and resolution preserve it, but `CustomCompleter.in_command_position()` returns true only for dictionary nodes. Once traversal reaches a custom completer leaf, `get_completions()` selects the fallback path completer instead of delegating to the declared completer. Thus a supported extension point does not reach execution.
- **Failure scenario:** Register `example` with an explicit value completer. After typing `example `, traversal lands on that completer object, returns false, and filesystem completion runs. The same occurs for a completer nested farther down the tree. Existing use by excluded commands was not examined.
- **Fix:** Have traversal identify the active completion provider and its remaining input, distinguishing dictionary navigation, an explicit completer and the default path fallback. Preserve the separate choice of whether completion should open while typing. Include `Completer` in the resolved completion-tree type to keep the public declaration and runtime contracts aligned.
- **Confidence / verification:** High for the adapter control flow; bounded severity because current command use of custom completers is outside scope.

## Original design notes (historical)

- **Keep the useful boundaries.** Typed navigation signals keep command results separate from Client's interpreter construction (`interpreter_signal_models.py:6-54`, `client.py:203-273`). Declarative autocomplete sentinels already separate declarations from runtime values (`autocompletes.py:7-52`). The `_enter`/`_loop`/`_exit` wrappers centralize family-wide behavior without requiring every hook to call `super()` (`base_interpreter.py:244-259`). Improve lifecycle ownership around those boundaries rather than replacing them wholesale.
- **Make runtime ownership explicit before splitting more classes.** A Client-owned shared state object addresses A1; a session-owned event/completion provider would reduce interpreter setup work in A2/A3. Pass the session service into this machinery instead of capturing a singleton at module import (`base_interpreter.py:54`, 222-227, 319-345). This gives a concrete way to construct isolated interpreters without changing a global service.
- **Strengthen the context contract incrementally.** `BaseCommand` distinguishes connected/disconnected command contexts, but `_BaseInterpreter` accepts bare `list[BaseCommand]` and its context field is always `BaseInterpreterContext` (`base_interpreter.py:57-64`; `context_models.py:7-19`). Interpreter selection-specific context types therefore do not flow through the dispatch signature. Make interpreter/command context relationships explicit where they currently require casts or assumptions; avoid a large generic hierarchy without demonstrated need.
- **Keep navigation explicit, reduce repeated state wiring.** The Client match statement is a reasonable small composition root. Its repeated reconstruction of context state is the cost to remove first (`client.py:210-267`). There is already a `_base_interpreter_context` property, but it too constructs a new model (`client.py:71-76`), so merely replacing repeated constructors with that property would not fix A1. A small context/interpreter factory can be considered after state ownership is corrected; a plugin registry is unnecessary for the current closed set.
- **Clarify parsing responsibility.** `BaseCommand` owns an argparse parser but exposes only `run(context)` (`base_command.py:28-35`, 54-58). A common parse/execute wrapper could centralize help and usage-error behavior if implementations duplicate it. Because command implementations are excluded, duplication or uncaught argparse `SystemExit` is not asserted as a finding.
- **Update lifecycle comments with the ownership change.** The base entry comment says Home has no websocket message loop (`base_interpreter.py:461-466`), while Home now starts it (`home_interpreter.py:31-32`). This is a small example of the maintenance cost of distributing the ownership rules across subclasses, not a separate defect.

## Original review notes (2026-10-02)

No files under consortium/client/commands were read, including registration modules. Imports naming those modules were read only as part of allowed infrastructure. No command-specific behavior, server authorization defect or existing custom-completer adoption is claimed. Event snapshot races and transport internals belong to the subsequent chunks. Project-local dependency source was inspected only for A1 with explicit reviewer coordination.

Static review only. No tests, lint, runtime probes, network requests, dependency installation or application edits were performed. Counts: high 0, med 5, low 1.
