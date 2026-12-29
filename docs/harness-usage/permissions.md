# Permissions and Approvals

## `permissions` section

Every tool call the agent makes is classified **safe**, **risky** or **forbidden**. The
tools classify their own calls, from each call's arguments; the rules here can change
that. The mode then decides whether a call runs, waits for your approval, or is refused:

| Risk \ mode | `allow_all` | `ask_risky` (default) | `ask_all` |
|-------------|-------------|-----------------------|-----------|
| safe        | runs        | runs                  | asks      |
| risky       | runs        | asks                  | asks      |
| forbidden   | refused     | refused               | refused   |

| Setting | Description | If omitted |
|---------|-------------|------------|
| `mode`  | `allow_all`, `ask_risky` or `ask_all`. `--permission-mode` overrides it, and `/permissions` changes it while the harness runs. | `ask_risky` |
| `rules` | The tool checks the call first. If it forbids the call, rules cannot change that. Otherwise the first matching rule sets the risk. With no match, the tool's classification stands. | `[]` |
| `audit_log` | The folder for the [audit log](audit-log.md), relative to the project root unless absolute. `null` turns the log off. | `data/harness/logs` |
| `max_tool_calls_per_turn` | How many tool calls a turn can make, so a model stuck in a loop stops by itself. A model that has used them up has to answer without tools, and a turn that asks for more is ended. Refused and rejected calls count too. | `50` |

## Permission rules

This example lets three Git commands run without asking, and keeps the agent from reading
keys:

```yaml title="data/harness/harness_config.yaml"
permissions:
  rules:
    - tool: run_shell
      when:
        command: { in: [git status, git diff, git log] }
        background: { eq: false }
      risk: safe
    - tool: read_file
      when:
        path: { glob: ["**/*.pem", "**/*.key"] }
      risk: forbidden
```

| Field  | Description |
|--------|-------------|
| `tool` | A tool name, or a pattern of names such as `mcp_*`. |
| `when` | Optional. Tests on the call's arguments, keyed by argument name; all must match. An argument the model leaves out is tested at its default value. Each test is one of `eq` (`1` does not match `true`), `in` (a list), `prefix`, `regex` or `glob` (see below). Without `when`, `opsec`, or `mitre`, the rule matches every call to the tool. |
| `opsec` | Optional (`task_agent` only). Filters by the target capability's OPSEC safety level (`SILENT`, `LOW`, `MODERATE`, `HIGH`, `CRITICAL`): `level`, `in`, `min_level`, `max_level`, and/or `untagged` (`true`/`false`). |
| `mitre` | Optional (`task_agent` only). Filters by the target capability's MITRE ATT&CK tags: `techniques` (parent IDs such as `T1059` also match sub-techniques such as `T1059.001`), `tactics` (slugs such as `discovery`, `credential-access`, `impact`), and/or `untagged` (`true`/`false`). |
| `risk` | `safe`, `risky` or `forbidden`. |

How the tests read a value:

- `regex` is searched for anywhere in the value: `git status` also matches
  `echo git status`. Anchor it as `^git status$` to match the whole value.
- `prefix` compares text only: `prefix: make` also matches `makeover`, and
  `prefix: docs/` matches `docs/../.env`. Use `glob` for paths.
- `glob` takes one path pattern or a list, `**` included. Backslashes count as forward
  slashes, and `.` and `..` are resolved first, so `notes/../.env` is tested as `.env`.
  `**/*.pem` also matches `/key.pem`. A rule that marks paths `safe` matches their case
  exactly; any other rule ignores case, so `**/*.pem` catches `KEY.PEM`.

A rule for `read_file` also covers `search_files`, which skips every file that reading
would be risky or forbidden for. `list_files` still shows the names of such files, and
`run_shell` can read them.

Some limits keep the rules from weakening the checks by accident:

- No rule can let through a call that its tool classifies as forbidden.
- A rule that marks calls `safe` never matches when an argument it tests holds a value
  that could chain another shell command (`;`, `&`, `|`, `<`, `>`, a backtick, `(`, `{`,
  `$` or a newline). The harness skips that rule and continues checking later rules. Arguments
  the rule does not test are not checked, so a `safe` rule for `run_shell` without
  `when` does make every command safe, apart from those the tool forbids.
- If a rule fails while matching a call, the call counts as risky, unless a later rule
  forbids it.
- A `safe` rule for `run_shell` that does not include `background: { eq: false }` also
  matches `background: true`, which removes the foreground command timeout.
- For `task_agent` rules using `opsec` or `mitre`:
  - Capability metadata is resolved from the connected server before approval and
    re-fetched fresh right before execution (and after a reviewer edits arguments). The
    capability's OPSEC level and MITRE technique IDs are shown in the approval prompt and
    audit log. If the server's capability metadata changes after review, or a server
    disconnects/re-authenticates, prior session approvals and stale reviews no longer
    apply. If the current policy requires approval, the harness refuses the stale
    call and a new call needs review.
  - Within one `mitre:` block, setting both `techniques` and `tactics` requires a
    technique record to satisfy both predicates (use separate rules to match either
    `techniques` or `tactics`). On `risk: safe` rules, **every** tagged technique record
    on the capability must match (and all of its tactics must be in `tactics`), and
    untagged capabilities never match `opsec` level bounds. On `risk: risky` or
    `risk: forbidden` rules, **any** single matching technique record triggers the rule.
  - Lookups fail closed: if the capability is unknown on the target agent, the server
    returns mismatched or unrecognized metadata, or metadata cannot be fetched, `safe`
    rules do not match while `risky` and `forbidden` OPSEC/MITRE rules still enforce
    their risk level.
- A rule naming an unknown tool prevents the model from loading. A pattern may
  match no tools yet. If it matches any, at least one must accept all the
  arguments in `when` together.
- Nothing in the file can turn off the checks: only the `--dangerously-skip-permissions`
  flag does.
- Unknown configuration fields, including a misspelt `permissions:`, are errors.
  The `llm.options` mapping accepts provider-specific keys.

## Reviewing a call

The review prompt shows the tool, its arguments, the risk and the reason for that
classification. It ignores buffered keystrokes and waits for a brief pause in typing
before accepting an answer. In one-shot mode (`--prompt`) calls that need approval
are rejected.

| Choice | Effect |
|--------|--------|
| **Approve** | Allow this call once. |
| **Session** | Remember this exact tool and argument combination for the current harness run. A forbidden call is still refused. |
| **Edit** | Submit revised arguments as a JSON object. The harness checks them again. A forbidden edit returns you to the review prompt. |
| **Reject** | Decline the call and optionally give the model a reason. |

If the model makes a call that you rejected again in the same turn, the harness refuses it
without asking you, and the model has to answer without using more tools. Your next prompt can
ask for the call again.

!!! warning
    A model can still say that something was done when it was not. Check an important result
    yourself, for example in the [audit log](audit-log.md).

Changing permission mode or clearing the conversation leaves session approvals in
place. For `task_agent`, an approval also depends on the server session and the
capability metadata reviewed. If a group of calls is awaiting review, cancelling
partway through discards new session approvals from that group.
