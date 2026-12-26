# Audit Log

Each decision is written as one JSON line to `audit-<date>.jsonl` in the [`permissions.audit_log`](permissions.md#permissions-section-optional)
folder (`data/harness/logs/` by default). Each line has the time (UTC), a
session ID shared by one harness run, and the call's ID, tool, arguments, risk and
reason. There are two kinds of line:

- `"event": "call"`: a call about to run (`"outcome": "allowed"`) or refused
  (`"refused"`), with the mode, whether the bypass flag is set, whether a reviewer edited
  it, and what decided it in `decided_by`: `policy` (the rules and mode),
  `reviewer`, `session_approval` (approved earlier for the session) or `bypass_flag`
  (it ran only because of `--dangerously-skip-permissions`).
- `"event": "review"`: your answer at the review prompt, in `answer`: `approve`,
  `approve_for_session`, `edit` (with `edited_args`) or `reject` (with your `message`).
  A rejected call has no `call` line, since it never runs.

The log replaces arguments named like secrets (`password`, `token`, `api_key` and so
on) and the values of recognized sensitive headers and bearer tokens with `[redacted]`.
It checks nested arguments too. Other secrets inside a command, such as a password given
as an option, are logged. Text longer than 2,000 characters is truncated. Keep secrets
out of free text such as rejection messages, which are logged without redaction.

If the log folder is unwritable, the model fails to load. If the harness cannot
write a call's record later, it refuses the call.
