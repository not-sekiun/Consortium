# Harness Configuration

By default, the harness loads its configuration from `data/harness/harness_config.yaml`. This
file controls the model, which servers the harness can log in to, what the agent may do
without asking, its workspace, how long a conversation can grow, how the output is drawn and
logging. The harness never writes to it. Restart the harness to apply changes.

The example shows the settings shipped with Consortium. Set `provider` and `model` to use
another model.

```yaml hl_lines="2 3" title="data/harness/harness_config.yaml"
llm:
  provider: ollama
  model: llama3.2
  options:
    base_url: http://localhost:11434
    temperature: 0.7
    num_ctx: 32768
  system_prompt: null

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
  rules: []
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

!!! warning
    The file is validated on startup. An unknown or misspelt setting, or a value of the
    wrong type, is reported with an error that names the setting. The interactive UI still
    opens, but has no model until you fix the file and restart it. Quote text that YAML would
    read as something else: a password of only digits has to be written `"123456"`.

The tables show the value the harness uses when you omit a setting and supply no
[override](#custom-configuration-and-command-line-overrides).

## `llm` section

| Setting | Description | If omitted |
|---------|-------------|------------|
| `provider` | Model provider: `ollama`, `openai`, or `anthropic` (case-insensitive). | Required |
| `model` | Model name passed to the provider integration (for example `llama3.2`, `gpt-4o-mini`, `claude-sonnet-4-5`). | Required |
| `options` | Extra keyword arguments forwarded to LangChain's `init_chat_model`. Cannot contain `model`, `model_name`, or `model_provider`. | `{}` |
| `system_prompt` | What the model is told before every conversation. `null` is the built-in prompt, and your own text replaces it. | `null` |

The built-in prompt explains what servers, agents, capabilities and the workspace are, how to
run something on a host, and a few rules, such as not to guess and not to repeat a declined
call. Small models depend on it. If you write your own, start from the built-in one, in
`consortium/harness/system_prompt.py`.

Options that suit one model can harm another, so take the temperature and similar settings
from the page of the model you use.

## `servers` section

Any number of servers, each under a name you choose. Start a name with an ASCII letter or
digit. The remaining characters can be ASCII letters, digits, `_`, `.` or `-`. The
[interactive client](../client-usage/client-configuration.md#servers-section) has a list of
its own in the same format, so you can give the agent other servers, or another account, than
you use yourself.

| Setting | Description | If omitted |
|---------|-------------|------------|
| `remote_host` | Server hostname or IP address. | Required |
| `remote_port` | Server port (`1`–`65535`). | Required |
| `username` | Account username. | Required |
| `password` | Account password. | Required |
| `use_tls` | Whether to connect over HTTPS and WSS. See [Connecting over TLS](#connecting-over-tls). | `false` |
| `tls_ca_file` | Path to a PEM file of the certificates to trust in place of the system's. | `null` |

If you configure servers, the harness opens a session for the first one at startup, or for
the one named with [`--server`](harness-usage-overview.md#command-line-options). It logs in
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

## `permissions` section

See [Permissions and Approvals](permissions.md#permissions-section).

## `workspace` section

See [Workspace and Background Jobs](workspace.md#workspace-section).

## `history` section

The harness remembers the conversation and sends it with each prompt. So that a long
session stays within the model's context window, the older part is summarized once the
conversation reaches a size you set: the model writes a summary, which replaces those
messages, and the most recent messages are kept word for word. The summary also carries your
own earlier messages word for word, the newest first if they do not all fit. A tool call is
never parted from its result. The UI says when this happens, since details of the agent's
replies and of tool results in the summarized part can be lost.

If a turn fails or you cancel it, the harness keeps the tool calls it already made and
their results, so that the agent does not repeat them. A turn that made none is forgotten.

| Setting | Description | If omitted |
|---------|-------------|------------|
| `summarize_at_tokens` | Summarize once the conversation reaches about this many tokens (estimated from its length; at least 1000). `null` keeps every message. | `24000` |
| `keep_tokens` | How much of the most recent conversation is kept word for word, in tokens. Must be less than `summarize_at_tokens`. | `6000` |

Set the limit below the model's context window, with room for the descriptions of the
tools, which take several thousand tokens. Ollama's default window is small, so the
shipped config sets `num_ctx` in `llm.options` to 32768. Raise it with the limit for a
longer conversation, or lower both if the model does not fit in memory. `/clear` starts a
new conversation at any time.

## `terminal` section

| Setting | Description | If omitted |
|---------|-------------|------------|
| `color` | `auto` colors the output on a terminal, unless [`NO_COLOR`](../getting-started/environment-variables.md#terminal-output) is set. `always` ignores that variable. `never` turns color off. | `auto` |
| `symbols` | What the [interactive UI](interactive-ui.md) is drawn with: `unicode`, `ascii`, or `auto` for Unicode if the terminal can show it. | `auto` |

## `logging` section

See [Logging](../server-usage/logging.md). The harness logs its requests to the Consortium
servers, one line for each at `DEBUG`, never with a request body or a password. The log is
written to the file only, never to the terminal. It is separate from the
[audit log](audit-log.md) of the agent's tool calls.

## Connecting over TLS

When the server is set up for [HTTPS](../server-usage/server-configuration.md#https), set
`use_tls` to `true`. The harness does not detect HTTPS and never falls back to HTTP, so the
setting must match the server.

For a private certificate authority, point `tls_ca_file` at the CA certificate bundle.
For a self-signed certificate, use a copy of the server's public certificate.

```yaml title="data/harness/harness_config.yaml"
servers:
  production:
    remote_host: 10.0.0.5
    remote_port: 9999
    username: alice
    password: alice-password
    use_tls: true
    tls_ca_file: data/harness/server.pem
```

The certificate must name the address in `remote_host`.

!!! warning
    Without `use_tls`, the harness sends the username and password unencrypted, even to a
    server that only accepts HTTPS.

## Custom configuration and command line overrides

To load a harness configuration file from a different location, use the
`-c`/`--harness-config` flag when starting the harness.

```shell
uv run consortium.py harness -c path/to/custom_harness_config.yaml
```

Every setting except `llm.options`, `servers` and `permissions.rules` can also be overridden
from the command line without editing the file (see
[Harness Usage Overview](harness-usage-overview.md#configuration-overrides)). Relative paths
in the file are resolved against the project root, and those passed to a flag against your
current working directory. See
[Configuration precedence](../server-usage/server-configuration.md#configuration-precedence)
for which value wins.
