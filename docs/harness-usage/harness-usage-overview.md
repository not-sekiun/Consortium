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

## In this guide

| Topic | What it covers |
|---|---|
| [Configuration](harness-configuration.md) | YAML file, model provider, servers, TLS and conversation history |
| [Interactive UI](interactive-ui.md) | Slash commands, replies and terminal behaviour |
| [Permissions and approvals](permissions.md) | Risk levels, rules and reviewing calls |
| [Audit log](audit-log.md) | Decision records, redaction and logging failures |
| [Workspace and background jobs](workspace.md) | File access, command limits and job cleanup |
| [Server tools](server-tools.md) | Tool reference and risk classifications |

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

Before launching, check the [harness configuration](harness-configuration.md) for your provider
and review the [permission settings](permissions.md).

## Launching the harness

Start the interactive UI from the project root:

```shell
uv run consortium.py harness
```

Ask in plain words. The model calls the tools it needs, and the harness asks you before a
risky one runs. The model's replies in this recording are scripted; the rest is real:

<div data-asciinema-cast="demos/harness_approval_demo.cast"></div>

Pass `-p`/`--prompt` to send a single prompt, print the model's reply, and exit without
opening the interactive UI:

```shell
uv run consortium.py harness -p "Say hello world."
```

In one-shot mode, configuration, backend, or model errors are printed to stderr and exit with
code `2`. In the interactive UI, pressing `Ctrl+C` at the prompt clears the input line, and
pressing `Ctrl+C` while a request is running cancels only the current line's handling, prints
`Interrupted.`, and returns to the prompt; interrupting the harness during startup or shutdown
exits with code `130`.

## Configuration file

The harness reads its configuration from `data/harness/harness_config.yaml`:

| Section       | Purpose                                                       | Reference                                                          |
|---------------|---------------------------------------------------------------|--------------------------------------------------------------------|
| `llm`         | Model provider, model, its options and the system prompt.     | [Harness Configuration](harness-configuration.md#llm-section)      |
| `servers`     | The servers the harness can log in to, with their credentials and TLS settings. | [Harness Configuration](harness-configuration.md#servers-section) |
| `permissions` | Which tool calls run, ask first or are refused, and the audit log. | [Permissions and Approvals](permissions.md)                   |
| `workspace`   | Folder of the file tools, and the time limit of commands.     | [Workspace and Background Jobs](workspace.md)                      |
| `history`     | How long the conversation can grow before it is summarized.   | [Harness Configuration](harness-configuration.md#history-section)  |
| `terminal`    | Color, and the symbols that the UI is drawn with.             | [Harness Configuration](harness-configuration.md#terminal-section) |
| `logging`     | Log level, destination, rotation, and retention.              | [Logging](../server-usage/logging.md)                              |

See [Configuration precedence](../server-usage/server-configuration.md#configuration-precedence)
for how flags, file settings and defaults interact.

## Command line options

| Flag                        | Description                                                                                         |
|-----------------------------|-----------------------------------------------------------------------------------------------------|
| `-c`, `--harness-config`    | Path to a custom harness YAML configuration file. Defaults to `data/harness/harness_config.yaml`.   |
| `-p`, `--prompt <text>`     | Send one prompt to the harness agent, print the reply to stdout, and exit instead of opening the UI. |
| `--server <name>`           | Name of the server in the [configuration file](harness-configuration.md#servers-section) to connect to at startup, instead of the first one. |
| `--dangerously-skip-permissions` | Run every tool call without asking, forbidden ones included. Only for a sandbox you can throw away. The status bar warns while it is on. |

### Configuration overrides

Every setting in the configuration file, except `llm.options`, `servers` and
`permissions.rules`, has a flag that replaces it for this run. Relative paths are resolved
against the current working directory. `none` stands for `null` in the flags that accept it.

| Flag | Setting | Description |
|------|---------|-------------|
| `--provider <provider>` | `llm.provider` | `openai`, `anthropic` or `ollama`. The `llm.options` in the file are still passed to it. |
| `--model <name>` | `llm.model` | Model to use. |
| `--system-prompt <text>` | `llm.system_prompt` | What to tell the model before every conversation, or `none` for the built-in prompt. |
| `--permission-mode <mode>` | `permissions.mode` | `allow_all`, `ask_risky` or `ask_all`. |
| `--audit-log <folder>` | `permissions.audit_log` | Folder for the [audit log](audit-log.md), or `none` to turn it off. |
| `--max-tool-calls <count>` | `permissions.max_tool_calls_per_turn` | End a turn that makes more tool calls than this. |
| `--workspace <folder>` | `workspace.root` | Folder the [file tools](workspace.md) are kept to. |
| `--command-timeout <seconds>` | `workspace.command_timeout_seconds` | Time limit for a shell command. |
| `--summarize-at-tokens <tokens>` | `history.summarize_at_tokens` | Summarize a conversation this long, or `none` to keep every message. |
| `--keep-tokens <tokens>` | `history.keep_tokens` | How much of the latest conversation is kept word for word. |
| `--color <when>` | `terminal.color` | `auto`, `always` or `never`. |
| `--symbols <set>` | `terminal.symbols` | `auto`, `unicode` or `ascii`. |

The flags for the `logging` section are listed in
[Logging](../server-usage/logging.md#command-line-flags).
