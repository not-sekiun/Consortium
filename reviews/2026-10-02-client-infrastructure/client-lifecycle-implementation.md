# Client lifecycle findings implemented

Implemented on `fix/code-review-fixes/client-lifecycle`, based on C3 commit `f46636dd`.

- B1: one session-lifetime receiver classifies every control response and event. A lock
  serializes complete control exchanges; cancellation invalidates the connection before
  another exchange can consume an abandoned response.
- B2: terminal reader/protocol failure records its cause, clears state and completes the
  pending operation. Interpreters race their running operation against that terminal
  signal, including while waiting for input. A separate ordered dispatcher reports
  callback failures and keeps consuming callbacks; callbacks may make control requests.
  Deliberate local close does not trigger receiver-failure recovery.
- B7: callback membership is validated before changing a wire subscription. Bulk setup
  rolls back prior acquisitions and bulk cleanup attempts every subscription.
- A2: interpreter cleanup runs in a final boundary after partial entry, command failure,
  cancellation and navigation. Connected interpreters record scoped subscriptions and
  attempt all cleanup before invoking their own exit hook. Navigation does not stop the
  session-owned receiver.
- C1: partial session connection closes both transports. REST/session local close is
  idempotent and independent of remote logout. Disconnect always attempts both transports,
  clears authentication and removes the service registry entry even if logout fails.
  REST reconnect creates a new HTTP session after a previous close. Cleanup is shielded
  through repeated cancellation while preserving cancellation as the caller's result.
- C2: response context ownership extends through each public download generator. Closing
  a public generator propagates to its underlying stream. The file-writing consumer owns
  the provided stream and closes it after write failure or cancellation. Direct consumers
  stopping before EOF must use `contextlib.aclosing()` (or call `aclose()`).

Validation: 398 client tests pass, including 42 new websocket/lifecycle/ownership cases.
Ruff and project-local offline pre-commit checks pass. Tests use synthetic release
metadata, guard protected paths and keep temporary files inside the worktree. No live
server or external network was used. C4 diagnostics remain outside this branch.
