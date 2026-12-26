# Interactive UI and Slash Commands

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
  [background job count](workspace.md#background-jobs), connected servers and permission mode.
- **Working indicator:** while the model answers (or a prompt waits for it to finish
  loading), a spinner below the output shows what it is waiting for and how long it has
  taken, for example `⠹ Thinking… 12s · Ctrl-C to interrupt`. It steps aside while a
  tool call waits for approval, and is not drawn on a `TERM=dumb` terminal.
- **Slash commands:** lines starting with `/` are executed as commands and tab-completed
  as you type; any other non-empty line is sent to the model.

## Slash commands

| Command    | Description                                                                              |
|------------|------------------------------------------------------------------------------------------|
| `/help`    | List all registered slash commands and their descriptions.                               |
| `/servers` | Show the Consortium servers, and which are connected. |
| `/connect <name>` | Connect to a server: its name, `user@host:port`, or `https://user@host:port` for TLS. |
| `/disconnect <name>` | Disconnect from a server. |
| `/clear`   | Clear conversation history. Connections, session approvals and background jobs remain active. |
| `/jobs [action]` | List, inspect output from, stop, or interactively manage background shell jobs (`list`, `output <id>`, `stop <id\|all>`, `clear`, `manage`). |
| `/permissions [mode]` | Show the permission mode, or set it to `allow_all`, `ask_risky` or `ask_all`. |
| `/exit`    | Quit the harness. `Ctrl+D` also quits at an empty, idle prompt. |

## Replies

The model's replies are rendered as Markdown. In a terminal without Unicode they are shown
as the model wrote them, and `--prompt` always prints them that way.

## Terminal adaptation

With `TERM=dumb` the harness uses a plain line prompt. It cancels calls that require
interactive approval and commands that need a password prompt because it cannot
safely handle those inputs on this terminal.

Before taking over stdout, the harness detects colour depth, Unicode support, and (on
256-colour and true-colour terminals) the terminal's own foreground/background palette so
the starfield blends with both light and dark themes. Respects `NO_COLOR`, `FORCE_COLOR`,
and `PROMPT_TOOLKIT_COLOR_DEPTH`, and falls back to plain ASCII symbols on terminals that
cannot render Unicode glyphs cleanly. The
[`terminal` section](configuration.md#terminal-section-optional) of the configuration file
sets both by hand.
