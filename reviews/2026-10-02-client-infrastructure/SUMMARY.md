# Client infrastructure refactor: final review

Finalized 2026-11-25 on `review/code-review-fixes`, against application commit
`6115adbd` plus the adapted generator-entry regression tests accompanying this record.
The original static review examined `149f5f88a76327a6566a3f132c029277d7fff57e`
on 2026-10-02.

## Final disposition

The requested client refactor is complete: **16 of the 17 original findings are
implemented and regression-tested. C4 remains open and explicitly deferred.** Remaining
severity counts are 0 high, 1 medium and 0 low. Completion of the requested work does not
mean that credential diagnostics or the entire client command surface have been audited.

This record supersedes earlier implementation-status notes. The finding files preserve
original evidence and line references as historical material, with final status tables
above that evidence. [progress.json](progress.json) preserves the original review ledger
and records the final remediation disposition separately.

## Implemented behavior

- **Shared state and parsing (A1, A5, A6):** Dataclass contexts preserve aliases, queued
  commands and selected-resource identity. Fresh default containers remain independent.
  Execution and completion share the quote/escape scanner, retain empty arguments and
  terminal backslashes, preserve quoted paths, and delegate explicit synchronous and
  asynchronous completers. Dispatch handles argparse help and usage exits centrally.
- **Command registration (A4, B3):** Help metadata comes from initialized command
  instances. Registration and removal update dispatch, help and completion together.
  Capability collisions assign local invocation names without mutating shared commands
  or changing the remote capability identifier. Re-entry clears old capability bindings.
- **Websocket lifetime (B1, B2, B7):** One session-owned receiver separates replies from
  events. Complete control exchanges are serialized; cancelling an exchange invalidates
  the transport before another exchange can consume its reply. An ordered dispatcher
  reports callback failures independently of the reader. Terminal failure wakes pending
  requests and an idle interpreter. Callback membership is checked before unsubscription.
- **Interpreter/session cleanup (A2, C1):** Cleanup runs after partial entry, navigation,
  exceptions and cancellation. Subscription cleanup attempts every release and invokes
  the final exit hook. Failed session acquisition rolls back both transports. Local
  `close()` is idempotent and independent of authentication or remote logout. Session
  removal clears the registry even when logout fails; current-session disconnect still
  returns the correct navigation signal. `ClientSession.disconnect()` requires a connected
  session and raises `ClientSessionNotConnectedError` otherwise. Cleanup uses `close()`
  when it must be safe after partial initialization.
- **REST boundary and streams (C2, C3):** The preferred REST refactor uses thin endpoint
  methods and shared request/JSON/stream helpers. HTTP sessions are created during connect
  and recreated after close. Login validates its bearer token fields; HTTP errors retain
  status and details even for malformed envelopes. Transport failures preserve their
  causes, invalid JSON becomes a protocol error, and cancellation propagates unchanged.
  Successful JSON values are returned without endpoint-specific root-shape validation.
  HTTP 204 or an explicit zero content length returns `None`; JSON `null` is also valid,
  including generator lifecycle HTTP 202 responses. Public download methods return the
  response-owning async generator directly. The file consumer closes it on success,
  write failure and cancellation. Other early-exit consumers must use `aclosing()` or
  explicitly call `aclose()`.
- **Completion state (A3, B4, B5):** A session retains its latest successful collection
  snapshots. Each interpreter starts a scoped background view; entry waits for event
  subscription setup, but does not wait for optional REST snapshots. Failed refreshes
  retain previous or empty data. Events schedule coalesced full-collection refreshes;
  an event during a fetch requests another fetch instead of replaying an old event delta.
  Agents and interaction share agent/task definitions, including registration/deletion.
  Listener/generator parameters and IDs refresh together. Template collections refresh
  on view entry. Initial tables render once data is available, or from cache, and remain
  suppressed inside template contexts. A view cancels its refresh task on close; the
  interpreter owns and removes the event subscriptions through its subscription wrapper.
- **Follow-up presentation fixes:** Session information handles an unknown release date
  without calling `datetime.fromisoformat(None)`. Client-session exception definitions
  and call sites consistently use the `Error` suffix.

The focused implementation records are [lifecycle](client-lifecycle-implementation.md),
[completion state](A3-B4-B5-completion-state.md),
[registration](IMPLEMENTED-command-registration.md),
[option conversion](B6-option-conversion.md), and
[disconnect recovery](IMPLEMENTED-session-disconnect-recovery.md).

## Finding disposition and regression evidence

| ID | Original severity | Final disposition | Primary regression coverage |
| --- | --- | --- | --- |
| A1 | Medium | Implemented: shared context identity | [contexts](../../tests/client_tests/test_interpreter_contexts.py), [dispatch](../../tests/client_tests/test_command_dispatch.py) |
| A2 | Medium | Implemented: guaranteed interpreter cleanup | [transport ownership](../../tests/client_tests/test_transport_ownership.py) |
| A3 | Medium | Implemented: optional background completion data | [completion interpreters](../../tests/client_tests/test_completion_interpreters.py) |
| A4 | Medium | Implemented: metadata from registered instances | [registration](../../tests/client_tests/test_command_registration.py) |
| A5 | Medium | Implemented: shared token grammar | [lexer](../../tests/client_tests/test_lexer.py), [completer](../../tests/client_tests/test_custom_completer.py) |
| A6 | Low | Implemented: custom completer delegation | [completer](../../tests/client_tests/test_custom_completer.py) |
| B1 | Medium | Implemented: one response/event receiver | [websocket lifecycle](../../tests/client_tests/test_websocket_lifecycle.py) |
| B2 | High | Implemented: supervised receiver and callback dispatcher | [websocket lifecycle](../../tests/client_tests/test_websocket_lifecycle.py), [transport ownership](../../tests/client_tests/test_transport_ownership.py) |
| B3 | Medium | Implemented: local capability names and consistent metadata | [registration](../../tests/client_tests/test_command_registration.py) |
| B4 | Medium | Implemented: snapshot/event reconciliation | [completion data](../../tests/client_tests/test_completion_data.py) |
| B5 | Low | Implemented: interaction agent lifecycle updates | [completion interpreters](../../tests/client_tests/test_completion_interpreters.py) |
| B6 | Medium | Implemented: identifier/value conversion roles | [option conversion](../../tests/client_tests/test_option_conversion.py) |
| B7 | Low | Implemented: callback membership validation | [websocket lifecycle](../../tests/client_tests/test_websocket_lifecycle.py) |
| C1 | Medium | Implemented: rollback, local close and logout-error recovery | [ownership](../../tests/client_tests/test_transport_ownership.py), [disconnect](../../tests/client_tests/test_session_disconnect.py) |
| C2 | Medium | Implemented: response and stream close propagation | [transport ownership](../../tests/client_tests/test_transport_ownership.py) |
| C3 | Medium | Implemented: consistent REST error classification/recovery | [REST API](../../tests/client_tests/test_client_rest_api.py), [recovery](../../tests/client_tests/test_rest_error_recovery.py) |
| C4 | Medium | Deferred: credential and authentication-response diagnostics | [outstanding finding](findings/C-session-transport.md#c4-sev-med-generic-diagnostics-serialize-credentials-and-authentication-responses) |

Additional regressions cover [generator/template listing visibility](../../tests/client_tests/test_generator_interpreter_entry.py)
and [known/unknown release dates](../../tests/client_tests/test_session_info.py).

## Final validation

**All 478 client tests pass** on the finalized working tree, including the exception
renames and the two adapted lifecycle tests. Changed files pass local offline pre-commit
checks for file hygiene, file size, JSON/YAML validity, Ruff lint and Ruff formatting.
Client source and client tests also pass scoped Ruff lint. The guarded test runner uses
synthetic release metadata and project-local temporary files, preventing protected-path
reads. No dependencies or remote hook repositories were downloaded.

A real FastAPI/Uvicorn server was driven on loopback with isolated state and inert test
components from `tests/api_tests/mocks`. The application code exercised was the code
committed as `292d7687`, before the subsequent exception rename in `6115adbd`; the final
478-test run covers that rename. No production component, real remote agent, user data,
external service or full backend test suite was exercised.

The headless client used the real entry point, prompt-toolkit pipe input, REST transport
and websocket transport. It dispatched **120 commands**, made **18 interpreter visits**
across all seven connected interpreter types, and exited cleanly with no completion
errors or dropped inputs. The run covered help, aliases, queued commands, session
selection/connect/disconnect, all interpreter/template contexts, option updates, inert
listener/generator lifecycles, task operations, and asset/artifact/payload transfers.
Downloaded contents matched their source fixtures.

Seven additional live check groups verified actual completer suggestions after resource,
listener, generator, task and agent changes, parameter suggestions, streaming byte
integrity, HTTP 202 null responses and view/session cleanup. Five failure scenarios
verified rejected credentials, a real HTTP 404 followed by successful commands, HTTP 401
session removal, server shutdown while idle, and connection refusal with retained cause.
The session-info null-release-date crash found in the first REPL attempt was fixed and
the complete successful run repeated afterward. The test server shut down normally.

A compact, tracked [validation record](validation-2026-11-25.json) preserves these results.
Detailed transcripts and the harness remain local under
`.scratch/live-client-smoke-20261125/`; that ignored directory is supplementary evidence,
not required by the client regression suite.

## Retained limits and deferred work

- **C4 remains open:** `RestAPI.__repr__` includes the password, and DEBUG response
  logging includes authentication response bodies. The refactor does not claim to redact
  passwords, bearer tokens or websocket tickets. This finding was explicitly excluded
  from the implementation scope and remains the sole unresolved original finding.
- Completion refreshes are eventually reconciled snapshots, not an atomic REST/event
  stream. A slow collection delays other collections in that view's refresh loop.
  There is no periodic retry; a later event or a new view retries a failed collection.
  Background completion HTTP 401 errors are reported without removing the session;
  foreground HTTP 401 and websocket terminal failure own navigation recovery.
- Proactive service-side session/socket revocation and composition-root/service-injection
  redesign remain separate work. Original design notes are options, not extra acceptance
  criteria for these 17 findings. Server authorization remains flat role-based access.
- The original review excluded command implementations. Targeted command changes and
  headless scenarios expanded validation, but do not constitute a new exhaustive command
  or security review, a full backend run, or validation of user-created components.

## Integration record

`review/code-review-fixes` is the authoritative combined implementation. Important
commits are `4b450f8e` (lifetimes), `0b96ebb6` (registration), `07ba5016` (conversion),
`1e97fed1` (disconnect recovery), `a2d435b2` (preferred REST refactor), `292d7687`
(completion integration and release-date fix), and `6115adbd` (exception naming).

The original C3 baseline was `f46636dd`; its REST implementation is superseded by
`a2d435b2`. Completion work from `b96e013f` and `e32564d7` was applied without retaining
those commits as ancestors, then committed as `292d7687`. Local `rest-errors` and
`completion-state` branches/worktrees were retired after verification. Their scratch
exception-name edits were saved separately before removal; the final rename is recorded
in `6115adbd`.

The remaining `client-lifecycle` tip `46227290` added generator listing behavior already
present here and a regression now adapted to background snapshots. The
`client-integration` tip `00fb1b4a` supplied the review-status documentation reconciled in
this finalization. Neither branch contains an additional application behavior needed for
the completed scope. These historical refs and scratch worktree paths are provenance,
not runtime dependencies or pending integration instructions.

## Original review scope

The 2026-10-02 static review covered 44 files and 5,320 lines: A had 0 high, 5 medium,
1 low; B had 1 high, 4 medium, 2 low; C had 0 high, 4 medium, 0 low. The original total
was 17 findings (1 high, 13 medium, 3 low). The original review did not execute tests,
lint or network probes. Later remediation and validation are recorded above.

The [manifest](MANIFEST.md) and original portion of [progress.json](progress.json)
preserve that inventory. Original evidence is retained in
[A](findings/A-repl-machinery.md), [B](findings/B-interpreter-events.md) and
[C](findings/C-session-transport.md). Their original source line numbers refer to the
reviewed snapshot and should not be used as current-code locations.
