# A3, B4 and B5: Optional completion views

Implemented on `fix/code-review-fixes/completion-state`, based on C3 and the
`client-lifecycle` fixes. C4 remains pending.

Each client session retains a `CompletionDataProvider` with its latest successful
collection snapshots. A connected interpreter opens a scoped view for its required
collections, installs lifecycle subscriptions, and starts managed background loading.
Entry and ordinary commands do not wait for completion REST requests. A failed load
reports the original exception and retains the previous or empty completion set.
Entry collection listings render after their first successful snapshot, or immediately
from an existing session snapshot.

The provider coalesces event notifications into fresh snapshots instead of replaying
event payloads over a snapshot. An event arriving during a fetch schedules another fetch.
An older event delivered after initialization also fetches current state. This handles
creates during partial subscription setup, including a deletion before its subscription
acknowledgment, without permanently resurrecting the earlier creation. It does not claim
an atomic REST snapshot and event stream. The lifecycle branch supplies the single reader
and installs local handlers before subscription acknowledgment.

Agents and agent interaction share the same agent/task collection definitions, including
agent registration and deletion and task creation and deletion. Repository resources,
listeners and generators use the same machinery. Listener/generator addition and update
events also refresh their snapshots and parameter-name completions. Template collections
have no corresponding event types and refresh when their interpreter view opens.
Interaction-specific task-output presentation remains a separate scoped subscriber.

Closing a view first prevents queued callbacks from restarting work, then cancels and
awaits its refresh task. The interpreter subsequently drains every recorded subscription
and invokes its final exit hook. Optional background REST 401 errors are reported through
the same completion error callback. Foreground REST 401 recovery and websocket terminal
failure remain interpreter/session responsibilities; this change does not implement the
separate service-side proactive session/socket revocation backlog.

Validation: all 425 client tests pass, including 27 new provider and interpreter cases.
They cover subscription acknowledgment interleavings, the partial create/delete
subscription gap, delayed callbacks, changes during a fetch, coalescing, failed/malformed
snapshots, session cache reuse, cancellation, successful deferred listings, all seven
connected interpreter types entering despite completion fetch failures, and live agent
registration/deletion in the interaction interpreter. Client source/tests pass Ruff.
Offline pre-commit checks pass for all changed files. Tests use synthetic release metadata,
guard protected paths, and keep temporary files inside the worktree. No live server was
exercised.
