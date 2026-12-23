# Harness Usage Overview

The Consortium **agentic harness** (`consortium harness`) is an early-stage LangChain and
LangGraph interface for interacting with an LLM alongside a Consortium server. It supports
both an interactive terminal UI and a one-shot CLI mode for single prompts, and connects
to the Consortium server through `consortium.api`.

!!! warning "Prototype"
    The agentic harness is currently a **prototype** under active development: its
    commands, configuration, and tool surface may change without notice.

    The agent can inspect and manage listeners, agent generators, agents (including
    queueing and waiting on agent tasks), and repository resources (including
    downloading resources to the workspace and uploading workspace files or directories
    as assets), subject to your permission settings. User and role administration are
    not exposed as harness tools.

## Installing backend dependencies

Harness dependencies are packaged in optional `uv` dependency groups so core server and
client installs stay lightweight. Sync the group for the LLM provider you intend to use:

=== "Ollama"

    ```shell
    uv sync --all-packages --group harness-ollama
    ```

    Ollama must be running locally (or at the configured `base_url`) with the selected
    model pulled before sending prompts.

=== "OpenAI"

    ```shell
    uv sync --all-packages --group harness-openai
    ```

    Set `OPENAI_API_KEY` in your environment before running the harness.

=== "Anthropic"

    ```shell
    uv sync --all-packages --group harness-anthropic
    ```

    Set `ANTHROPIC_API_KEY` in your environment before running the harness.

To install the base LangChain/LangGraph harness dependencies without a specific provider
package, use `--group harness`.

## Configuration

By default, the harness reads its YAML configuration from
`data/harness/harness_config.yaml`. The example adds two permission rules to the
shipped configuration, which starts with `rules: []`.

```yaml title="data/harness/harness_config.yaml"
llm:
  provider: ollama
  model: llama3.2
  options:
    base_url: http://localhost:11434
    temperature: 0.7

servers:
  local:
    remote_host: 127.0.0.1
    remote_port: 9999
    username: admin
    password: admin

permissions:
  mode: ask_risky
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
  audit_log: logs
  max_tool_calls_per_turn: 50

workspace:
  root: ../../workspace
  command_timeout_seconds: 120

history:
  summarize_at_tokens: 24000
  keep_tokens: 6000
```

### `llm` section (required)

| Field      | Description                                                                                                       |
|------------|-------------------------------------------------------------------------------------------------------------------|
| `provider` | Model provider: `ollama`, `openai`, or `anthropic` (case-insensitive).                                            |
| `model`    | Non-empty model name passed to the provider integration (for example `llama3.2`, `gpt-4o-mini`, `claude-sonnet-4-5`). |
| `options`  | Optional mapping of extra keyword arguments forwarded to LangChain's `init_chat_model`. Cannot contain `model`, `model_name`, or `model_provider`. |

### `servers` section (optional)

Give each configured server a name starting with an ASCII letter or digit. The
remaining characters can be ASCII letters, digits, `_`, `.` or `-`. Each server
entry requires all four fields.

| Field         | Description                                                                            |
|---------------|----------------------------------------------------------------------------------------|
| `remote_host` | Consortium server hostname or IP address. |
| `remote_port` | Consortium server port (`1`–`65535`).                                                  |
| `username`    | Account username used to authenticate against the server's REST API.                   |
| `password`    | Account password (stored in memory as Pydantic `SecretStr` and never echoed in errors). |

At startup the harness opens a session for the first configured server. It logs in
on the first request, which in the interactive UI is normally the banner's request
for server details. Several sessions can be open at once.

- `/servers` lists them, with the version of each one that is connected.
- `/connect <name>` connects to one of them. `/connect user@host:port` connects to a
  server that is not in the file, under that address as its name: it asks for the
  password without showing it, and forgets the server when the harness exits. The port
  defaults to 9999.
- `/disconnect <name>` logs out of one. The server itself keeps running.

The server tools can connect only to servers listed by `/servers`. They identify
servers by name and do not return their passwords. On exit the harness attempts
to log out of every connected server.

| Tool | Description | Risk |
|------|-------------|------|
| `list_servers` | List the servers by name, and whether each is connected. | safe |
| `connect_server` | Connect to a server. The approval prompt shows its address and username. | risky, or forbidden for an unknown name |
| `disconnect_server` | Disconnect from a server. | safe |

These tools read from a connected server, and are all **safe**: `get_server_info`,
`get_server_config`, `list_agents`, `get_agent`, `list_agent_tasks`, `get_task`,
`wait_for_task`, `list_listeners`, `get_listener`, `list_listener_templates`,
`get_listener_template`, `list_agent_templates`, `get_agent_template`,
`list_generators`, `get_generator`, `list_resources` and `get_resource` (the last two
take `resource: payload | artifact | asset`).

These tools modify state on a connected server, and are all **risky**:

- **Listeners:** `create_listener`, `update_listener`, `delete_listener`,
  `manage_listener` (`action: start | stop | cancel`)
- **Agent generators:** `create_generator`, `update_generator`, `delete_generator`,
  `manage_generator` (`action: start | stop | cancel`)
- **Agents and tasks:** `update_agent`, `delete_agent`, `task_agent`, `delete_task`
- **Repository metadata:** `update_resource`, `delete_resource`
  (`resource: payload | artifact | asset`)

When a `workspace` section is configured, the agent also gets two repository transfer
tools: `download_resource` (`resource: payload | artifact | asset`) and `upload_asset`.
They are **risky** for valid workspace paths and **forbidden** for any path the
workspace file tools forbid (paths outside `root`, links, protected harness files,
`.git`, and hard links on downloads). Transfers are capped at 500 MiB and 600 seconds
and serialize with other calls on that server while in flight. `upload_asset` packs a
local directory into a ZIP archive automatically (up to 10,000 entries and 500 MiB)
while skipping links, hard-linked files, `.git`, and protected paths, and refuses to
bundle potential secret files inside a directory upload.

Every server tool except `list_servers` takes the server's name as its `server`
argument, so a permission rule can treat servers or resource types differently. For
example, this lets the agent connect to `lab` and start listeners on `lab` without
asking:

```yaml
permissions:
  rules:
    - tool: connect_server
      when:
        server: { eq: lab }
      risk: safe
    - tool: manage_listener
      when:
        server: { eq: lab }
        action: { eq: start }
      risk: safe
```

!!! warning
    A broad rule such as `tool: "*"` with `risk: safe` now also covers mutating server
    tools (`task_agent`, `delete_*`, `create_*`, `manage_*`, `update_*`, `upload_asset`,
    `download_resource`) on matching servers. Scope `safe` rules to specific tool names
    and `when:` conditions. Note also that a `safe` rule on `task_agent` matching only
    `command` (for example `command: { eq: shell }`) approves any value passed in
    `arguments`, and the shell-metacharacter guard does not inspect nested fields inside
    `arguments`.

In one-shot mode (`--prompt`) nobody can approve a connection, so with the default
`ask_risky` mode the agent has only the first server unless a rule like this one allows
more.

### `permissions` section (optional)

Every tool call the agent makes is classified **safe**, **risky** or **forbidden**. The
tools classify their own calls, from each call's arguments; the rules here can change
that. The mode then decides whether a call runs, waits for your approval, or is refused:

| Risk \ mode | `allow_all` | `ask_risky` (default) | `ask_all` |
|-------------|-------------|-----------------------|-----------|
| safe        | runs        | runs                  | asks      |
| risky       | runs        | asks                  | asks      |
| forbidden   | refused     | refused               | refused   |

| Field   | Description |
|---------|-------------|
| `mode`  | `allow_all`, `ask_risky` or `ask_all`. `--permission-mode` overrides it, and `/permissions` changes it while the harness runs. |
| `rules` | The tool checks the call first. If it forbids the call, rules cannot change that. Otherwise the first matching rule sets the risk. With no match, the tool's classification stands. |
| `audit_log` | The folder for the audit log (see below), relative to the config file's folder unless absolute. Defaults to `logs`; `null` turns the log off. |
| `max_tool_calls_per_turn` | End a turn that makes more tool calls than this, so a model stuck in a loop stops by itself. Refused and rejected calls count too. Defaults to 50. |

Each rule has:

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

Some limits keep the rules from weakening the checks by accident:

- No rule can let through a call that its tool classifies as forbidden.
- A rule that marks calls `safe` never matches when an argument it tests holds a value
  that could chain another shell command (`;`, `&`, `|`, `<`, `>`, a backtick, `(` or
  a newline). The harness skips that rule and continues checking later rules. Arguments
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

#### Reviewing a call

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

Changing permission mode or clearing the conversation leaves session approvals in
place. For `task_agent`, an approval also depends on the server session and the
capability metadata reviewed. If a group of calls is awaiting review, cancelling
partway through discards new session approvals from that group.

#### Audit log

Each decision is written as one JSON line to `audit-<date>.jsonl` in the `audit_log`
folder (`data/harness/logs/` with the shipped config). Each line has the time (UTC), a
session id shared by one harness run, and the call's id, tool, arguments, risk and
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
on) and recognized sensitive headers and bearer tokens with `[redacted]`. It checks
nested arguments too. Text longer than 2,000 characters is truncated. Keep secrets
out of free text such as rejection messages, which are logged without redaction.

If the log folder is unwritable, the model fails to load. If the harness cannot
write a call's record later, it refuses the call.

### `workspace` section (optional)

Gives the agent file tools and a shell. Without this section it has neither.

| Field | Description |
|-------|-------------|
| `root` | The folder the file tools are kept to, relative to the config file's folder unless absolute. Created if missing. The shipped config uses the project's `workspace/` folder. |
| `command_timeout_seconds` | Time limit for foreground commands in seconds. Defaults to 120. Background jobs have no time limit. |

| Tool | Description | Risk |
|------|-------------|------|
| `list_files` | List files and folders that match a pattern. | safe |
| `search_files` | Find the lines that contain a text. Skips files that may hold secrets. | safe |
| `read_file` | Read a text file, in parts if it is long. | safe, or risky for files that may hold secrets (`.env`, `*.pem`, `id_rsa` and so on) |
| `write_file` | Create or replace a text file. | risky |
| `edit_file` | Replace one piece of text that occurs exactly once. | risky |
| `run_shell` | Run a command in PowerShell on Windows, or bash (else `sh`) on Linux and macOS. Set `background: true` to launch long-running programs in the background and get a `job_id`. | risky |
| `manage_shell_job` | List background shell jobs (`list`), read status and incremental output (`output`), or stop a job and its child processes (`stop`). | safe |

The file tools treat these paths as forbidden:

- anything outside `root`, including through `..`, an absolute path or a link
- a path that goes through a link inside `root`: the agent is told the real path instead
- the harness's own config file and audit log folder
- for writing, anything in a `.git` folder and any file with more than one hard link
- on Windows, names with a special meaning, such as `NUL` or `file.txt:stream`, and
  network paths such as `\\host\share`

!!! warning
    `root` does not confine shell commands. They start there, but can reach everything
    your account can, the harness's config included. Read each command before approving
    it, and only use `allow_all` in a container or virtual machine you can throw away.

These limits apply to every shell command:

- A few obviously destructive commands, such as deleting a drive or home folder or
  formatting a disk, are forbidden. This catches accidents, not a determined attempt.
- The harness stops a running command if it detects more than 20 MiB of combined
  output. Foreground commands also stop at the configured timeout or on `Ctrl+C`.
- Commands receive no input on standard input.
- Environment variables whose names look like secrets, such as `OPENAI_API_KEY`, are not
  passed on.
- Long foreground output is shortened to its start and end.

#### Background jobs

Up to 10 jobs can run at once. They continue across turns, including after `/clear`.
The status bar shows the running count while any jobs are active, then the number of
finished jobs still available. The harness retains the 20 most recently finished
jobs and their temporary logs, skipping logs still being read during cleanup.

`/jobs clear` removes finished jobs and their logs. `/jobs stop all` requests that
all running jobs stop. On a clean exit the harness stops background jobs and cleans
up temporary logs, including at the end of a one-shot prompt.

On Windows, job objects also terminate the processes if the harness exits abruptly.
On Linux and macOS, abrupt termination can leave child processes running. Processes
that start a separate session can also survive a stop request.

### `history` section (optional)

The harness remembers the conversation and sends it with each prompt. So that a long
session stays within the model's context window, the older part is summarized once the
conversation reaches a size you set: the model writes a summary, which replaces those
messages, and the most recent messages are kept word for word. A tool call is never
parted from its result. The UI says when this happens, since details in the summarized
part can be lost.

| Field | Description |
|-------|-------------|
| `summarize_at_tokens` | Summarize once the conversation reaches about this many tokens (estimated from its length; at least 1000). `null` keeps every message. Defaults to 24000. |
| `keep_tokens` | How much of the most recent conversation is kept word for word, in tokens. Must be less than `summarize_at_tokens`. Defaults to 6000. |

Set the limit below the model's context window. Ollama's default window is small, so for
a longer conversation raise `num_ctx` in `llm.options` as well. `/clear` starts a new
conversation at any time.

## Launching the harness

Start the interactive UI from the project root:

```shell
uv run consortium.py harness
```

Pass `-c`/`--harness-config` to load a different YAML configuration file, or
`-p`/`--prompt` to send a single prompt, print the model's reply, and exit without
opening the interactive UI:

```shell
uv run consortium.py harness -c path/to/harness_config.yaml
uv run consortium.py harness -c data/harness/harness_config.yaml -p "Say hello world."
```

| Flag                        | Description                                                                                         |
|-----------------------------|-----------------------------------------------------------------------------------------------------|
| `-c`, `--harness-config`    | Path to a custom harness YAML configuration file. Defaults to `data/harness/harness_config.yaml`.   |
| `-p`, `--prompt <text>`     | Send one prompt to the harness agent, print the reply to stdout, and exit instead of opening the UI. |
| `--permission-mode <mode>`  | `allow_all`, `ask_risky` or `ask_all`. Overrides `permissions.mode` in the configuration file. |
| `--dangerously-skip-permissions` | Run every tool call without asking, forbidden ones included. Only for a sandbox you can throw away. The status bar warns while it is on. |

In one-shot mode (`--prompt`), configuration, backend, or model errors are printed to
stderr and exit with code `2`. In the interactive UI, pressing `Ctrl+C` at the prompt
clears the input line, and pressing `Ctrl+C` while a request is running cancels only the
current line's handling, prints `Interrupted.`, and returns to the prompt; interrupting
the harness during startup or shutdown exits with code `130`.

## Interactive UI and slash commands

Without `--prompt`, both standard input and standard output must be terminals.
The interactive UI keeps the prompt open while the model replies. You can draft the
next message, but `Enter` cannot submit it until the current turn finishes. During
slash commands the main prompt is read-only. Passwords and review answers use a
separate prompt.

- **Startup banner:** displays the Consortium banner over a twinkling starfield alongside
  harness and server details loaded in the background. Once you submit your first line,
  the banner remains in scrollback as last drawn.
- **Background model loading:** the model initializes in a worker thread while the prompt
  is already responsive. The status bar at the bottom shows loading progress, the active
  `<provider>:<model>`, or why no model could be loaded. It also shows the
  [background job count](#background-jobs), connected servers and permission mode.
- **Working indicator:** while the model answers (or a prompt waits for it to finish
  loading), a spinner below the output shows what it is waiting for and how long it has
  taken, for example `⠹ Thinking… 12s · Ctrl-C to interrupt`. It steps aside while a
  tool call waits for approval, and is not drawn on a `TERM=dumb` terminal.
- **Slash commands:** lines starting with `/` are executed as commands and tab-completed
  as you type; any other non-empty line is sent to the model.

| Command    | Description                                                                              |
|------------|------------------------------------------------------------------------------------------|
| `/help`    | List all registered slash commands and their descriptions.                               |
| `/servers` | Show the Consortium servers, and which are connected. |
| `/connect <name>` | Connect to a server: its name, or `user@host:port`. |
| `/disconnect <name>` | Disconnect from a server. |
| `/clear`   | Clear conversation history. Connections, session approvals and background jobs remain active. |
| `/jobs [action]` | List, inspect output from, stop, or interactively manage background shell jobs (`list`, `output <id>`, `stop <id\|all>`, `clear`, `manage`). |
| `/permissions [mode]` | Show the permission mode, or set it to `allow_all`, `ask_risky` or `ask_all`. |
| `/exit`    | Quit the harness. `Ctrl+D` also quits at an empty, idle prompt. |

### Replies

The model's replies are rendered as Markdown. In a terminal without Unicode they are shown
as the model wrote them, and `--prompt` always prints them that way.

### Terminal adaptation

With `TERM=dumb` the harness uses a plain line prompt. It cancels calls that require
interactive approval and commands that need a password prompt because it cannot
safely handle those inputs on this terminal.

Before taking over stdout, the harness detects colour depth, Unicode support, and (on
256-colour and true-colour terminals) the terminal's own foreground/background palette so
the starfield blends with both light and dark themes. Respects `NO_COLOR`, `FORCE_COLOR`,
and `PROMPT_TOOLKIT_COLOR_DEPTH`, and falls back to plain ASCII symbols on terminals that
cannot render Unicode glyphs cleanly.
