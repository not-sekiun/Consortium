# Harness Configuration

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
    use_tls: false
    tls_ca_file: null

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
  audit_log: data/harness/logs
  max_tool_calls_per_turn: 50

workspace:
  root: workspace
  command_timeout_seconds: 120

history:
  summarize_at_tokens: 24000
  keep_tokens: 6000

terminal:
  color: auto
  symbols: auto

logging:
  level: INFO
  log_file: "data/harness/logs/{time}.log"
  rotation: null
  retention: 1
```

Relative paths in the file are resolved against the project root. Most settings can also be
[overridden on the command line](harness-usage-overview.md#configuration-overrides) for one
run.

## `llm` section (required)

| Field      | Description                                                                                                       |
|------------|-------------------------------------------------------------------------------------------------------------------|
| `provider` | Model provider: `ollama`, `openai`, or `anthropic` (case-insensitive).                                            |
| `model`    | Non-empty model name passed to the provider integration (for example `llama3.2`, `gpt-4o-mini`, `claude-sonnet-4-5`). |
| `options`  | Optional mapping of extra keyword arguments forwarded to LangChain's `init_chat_model`. Cannot contain `model`, `model_name`, or `model_provider`. |

## `servers` section (optional)

The shipped file defines a `local` server. The interactive client has a list of
[its own](../client-usage/client-usage-overview.md#launching-the-client) in the same format, so
you can give the agent other servers, or another account, than you use yourself. Omitting `servers` leaves the harness
with no configured servers. Start each name with an ASCII letter or digit. The
remaining characters can be ASCII letters, digits, `_`, `.` or `-`. Each entry
requires `remote_host`, `remote_port`, `username` and `password`.

| Field         | Description                                                                            |
|---------------|----------------------------------------------------------------------------------------|
| `remote_host` | Consortium server hostname or IP address. |
| `remote_port` | Consortium server port (`1`–`65535`).                                                  |
| `username`    | Account username used to authenticate against the server's REST API.                   |
| `password`    | Account password (stored in memory as Pydantic `SecretStr` and never echoed in errors). |
| `use_tls`     | Whether to connect over HTTPS and WSS (default `false`).                               |
| `tls_ca_file` | Path to a PEM file of the certificates to trust in place of the system's (default `null`). Relative paths are resolved against the project root. |

Set `use_tls` to `true` for a server set up for
[HTTPS](../server-usage/server-configuration.md#https). If its certificate is self-signed,
copy the certificate (not its private key) to the harness and point `tls_ca_file` at it. The
certificate must name the address in `remote_host`. HTTPS is not detected, and there is no
fallback to HTTP.

!!! warning
    Without `use_tls`, the harness sends the username and password unencrypted, even to a
    server that only accepts HTTPS.

If you configure servers, the harness opens a session for the first one at startup, or for
the one named with [`--server`](harness-usage-overview.md#launching-the-harness). It logs in
on the first request, which in the interactive UI is normally the banner's request
for server details. Several sessions can be open at once.

- `/servers` lists them, with the version of each one that is connected.
- `/connect <name>` connects to one of them. `/connect user@host:port` connects to a
  server that is not in the file, under that address as its name: it asks for the
  password without showing it, and forgets the server when the harness exits. The port
  defaults to 9999. `/connect https://user@host:port` does the same over TLS, for a
  certificate the system trusts. If you need a custom trust file, configure the
  server in YAML with `use_tls: true` and `tls_ca_file`.
- `/disconnect <name>` logs out of one. The server itself keeps running.

The server tools can connect only to servers listed by `/servers`. They identify
servers by name and do not return their passwords. On exit the harness attempts
to log out of every connected server.

See [Server tools](server-tools.md) for the tool list and risk classifications.

## `history` section (optional)

The harness remembers the conversation and sends it with each prompt. So that a long
session stays within the model's context window, the older part is summarized once the
conversation reaches a size you set: the model writes a summary, which replaces those
messages, and the most recent messages are kept word for word. A tool call is never
parted from its result. The UI says when this happens, since details in the summarized
part can be lost.

If a turn fails or you cancel it, the harness keeps the tool calls it already made and
their results, so that the agent does not repeat them. A turn that made none is forgotten.

| Field | Description |
|-------|-------------|
| `summarize_at_tokens` | Summarize once the conversation reaches about this many tokens (estimated from its length; at least 1000). `null` keeps every message. Defaults to 24000. |
| `keep_tokens` | How much of the most recent conversation is kept word for word, in tokens. Must be less than `summarize_at_tokens`. Defaults to 6000. |

Set the limit below the model's context window, with room for the descriptions of the
tools, which take several thousand tokens. Ollama's default window is small, so the
shipped config sets `num_ctx` in `llm.options` to 32768. Raise it with the limit for a
longer conversation, or lower both if the model does not fit in memory. `/clear` starts a
new conversation at any time.

## `terminal` section (optional)

How the [interactive UI](interactive-ui.md) is drawn.

| Field | Description |
|-------|-------------|
| `color` | `auto`, the default, uses color unless [`NO_COLOR`](../getting-started/environment-variables.md#terminal-output) is set. `always` ignores that variable, and `never` turns color off. |
| `symbols` | What the UI is drawn with: `unicode`, `ascii`, or `auto`, the default, for Unicode if the terminal can show it. |

## `logging` section (optional)

The harness logs its requests to the Consortium servers, one line for each at `DEBUG`, never
with a request body or a password. The log is written to the file only, never to the terminal.
It is separate from the [audit log](audit-log.md) of the agent's tool calls.

| Field | Description |
|-------|-------------|
| `level` | The minimum level to log. Defaults to `INFO`. Set it to `DEBUG` to see every request. |
| `log_file` | The file to write. `{time}` is replaced with the time the harness started. Defaults to `null`, which turns the log off. |
| `rotation` | When to start a new file, such as `"10 MB"` or `"1 day"`. Defaults to `null`, which never does. |
| `retention` | How many old files to keep, or for how long. Defaults to 1. |

## Other settings

- [Permissions and approvals](permissions.md) covers `permissions` and the
  [audit log](audit-log.md).
- [Workspace and background jobs](workspace.md) covers `workspace` and its limits.
