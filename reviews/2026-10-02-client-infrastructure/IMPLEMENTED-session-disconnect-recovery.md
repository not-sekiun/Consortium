# Current-session disconnect recovery

Finalized 2026-11-25 in `review/code-review-fixes`. Implementation provenance: `1e97fed1`.
The [final review](SUMMARY.md) is authoritative for the preferred REST refactor, current
478-test validation, real local-server coverage and the explicitly deferred C4 finding.
The original branch validation below is historical and is not the final test count.

C1 cleanup removes the local session even if remote logout fails. The session command
must therefore finish its navigation decision after reporting that failure. Its helper
now reports expected client and transport cleanup errors locally, allowing the existing
command handler to return `ExitClientSessionSignal` for the current session and
`ContinueSignal` for another session or a disconnected interpreter. The original error
is retained in the diagnostic. Successful disconnects keep their success message.

Eight regression cases exercise the real session service, session and REST cleanup
methods: current, foreign and disconnected contexts with successful/failed logout; an
actual interpreter loop that must not prompt again after current-session removal; and
exit continuing cleanup of other sessions after one logout fails. No transport behavior,
session removal policy or C4 diagnostics policy was changed.

Original branch validation (442-test stage): all 442 client tests pass, including these eight cases. Ruff lint/format and
local offline pre-commit checks pass. Tests use synthetic release metadata, protected-path
guards and project-local temporary files. No live server was used.
