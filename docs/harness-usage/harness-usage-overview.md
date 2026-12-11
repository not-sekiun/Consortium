# Harness Usage Overview

The Consortium **agentic harness** (`consortium harness`) is an early-stage LangChain and
LangGraph interface for interacting with an LLM alongside a Consortium server. It supports
both an interactive terminal UI and a one-shot CLI mode for single prompts, and connects
to the Consortium server through `consortium.api`.

!!! note
    The harness is actively being developed and currently ships with an interactive shell,
    model backend loading, and a `/version` sanity-check command wired through a LangGraph
    `ToolNode`.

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
`data/harness/harness_config.yaml`.

```yaml title="data/harness/harness_config.yaml"
llm:
  provider: ollama
  model: llama3.2
  options:
    base_url: http://localhost:11434
    temperature: 0.7

server:
  remote_host: 127.0.0.1
  remote_port: 9999
  username: admin
  password: admin
```

### `llm` section (required)

| Field      | Description                                                                                                       |
|------------|-------------------------------------------------------------------------------------------------------------------|
| `provider` | Model provider: `ollama`, `openai`, or `anthropic` (case-insensitive).                                            |
| `model`    | Non-empty model name passed to the provider integration (for example `llama3.2`, `gpt-4o-mini`, `claude-sonnet-4-5`). |
| `options`  | Optional mapping of extra keyword arguments forwarded to LangChain's `init_chat_model`. Cannot contain `model`, `model_name`, or `model_provider`. |

### `server` section (optional)

| Field         | Description                                                                            |
|---------------|----------------------------------------------------------------------------------------|
| `remote_host` | Consortium server hostname or IP address (defaults match `data/client/client_config.json`). |
| `remote_port` | Consortium server port (`1`–`65535`).                                                  |
| `username`    | Account username used to authenticate against the server's REST API.                   |
| `password`    | Account password (stored in memory as Pydantic `SecretStr` and never echoed in errors). |

If the `server` section is omitted, the interactive UI still starts and can talk to the
configured model, but server details in the startup banner and `/version` are unavailable.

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

In one-shot mode (`--prompt`), configuration, backend, or model errors are printed to
stderr and exit with code `2`. Interrupting the interactive UI with `Ctrl+C` while a
request is running exits with code `130`.

## Interactive UI and slash commands

When launched without `--prompt`, the harness opens an interactive `prompt_toolkit` UI:

- **Startup banner:** displays the Consortium banner over a twinkling starfield alongside
  harness and server details loaded in the background. Once you submit your first line,
  the banner remains in scrollback as last drawn.
- **Background model loading:** the model initializes in a worker thread while the prompt
  is already responsive. The status bar at the bottom shows loading progress, the active
  `<provider>:<model>`, or why no model could be loaded.
- **Slash commands:** lines starting with `/` are executed as commands and tab-completed
  as you type; any other non-empty line is sent to the model.

| Command    | Description                                                                              |
|------------|------------------------------------------------------------------------------------------|
| `/help`    | List all registered slash commands and their descriptions.                               |
| `/version` | Query the configured Consortium server's version and release codename through LangGraph. |
| `/exit`    | Quit the harness (`Ctrl+D` also quits).                                                  |

### Terminal adaptation

Before taking over stdout, the harness detects colour depth, Unicode support, and (on
256-colour and true-colour terminals) the terminal's own foreground/background palette so
the starfield blends with both light and dark themes. Respects `NO_COLOR`, `FORCE_COLOR`,
and `PROMPT_TOOLKIT_COLOR_DEPTH`, and falls back to plain ASCII symbols on terminals that
cannot render Unicode glyphs cleanly.
