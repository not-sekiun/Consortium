# Debug Console Plugin

Attaches an interactive Python REPL directly to the running server process with all
extension services pre-loaded in scope.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.plugins.debug_console_plugin` |
| Extension path     | `plugins/debug_console` |
| Enabled by default | No |
| Autostart          | Yes |

## Behavior

When started, the plugin opens a `prompt_toolkit` session on the server terminal:

```text
Consortium (Debug) >
```

Expressions execute directly on the server's asyncio event loop, so both synchronous and
`await` expressions run without wrapping them in `asyncio.run`:

```text
Consortium (Debug) > listeners_service.get_all_listeners()
Consortium (Debug) > await agents_service.get_agent_by_agent_id(agent_id)
```

Key behaviors:

- **Namespace:** The REPL globals dictionary is initialized from `vars(self.services)`,
  exposing every service on `ExtensionServices` by attribute name (`listeners_service`,
  `agents_service`, `logging_service`, and so on).
- **Tab completion:** Completes service names and their public attributes and methods,
  labeled `meth` or `attr` in the completion menu.
- **Formatting and persistence:** Non-`None` expression results are pretty-printed with
  `rich`. Variable assignments persist across lines by copying locals from each executed
  async wrapper back into the shared globals dictionary.
- **Multiline input:** Any line ending with `:` enters multiline mode. Submit with
  `Meta+Enter` (or `Esc` followed by `Enter`); cancel with `Ctrl+C`.
- **Errors and exiting:** Exceptions print a trimmed traceback showing the innermost frame.
  Type `exit` or `exit()` to close the REPL without stopping the server (stop the server
  with `Ctrl+C` as usual).
- **Log output handling:** During `on_started`, the plugin replaces the server's default
  `stdout` log sink with a `StdoutProxy` so server log lines do not corrupt the active
  prompt.

## Enabling and usage

Enable the plugin and start the server from an interactive terminal:

```shell
uv run consortium.py extension enable plugins/debug_console
```

Both `stdin` and `stdout` must be interactive TTYs. If either stream is missing, redirected,
or closed, `on_started` raises `PluginStartError` naming the affected streams.

## Notes

- This plugin provides unrestricted `exec`/`eval` access to live server state with no
  sandboxing. Anyone with access to the server terminal has full control over the server
  process. Keep it disabled outside development environments.
