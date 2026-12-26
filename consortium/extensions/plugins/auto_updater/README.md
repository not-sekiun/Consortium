# Auto Updater Plugin

Checks whether a newer Consortium release has been published and, when confirmed by an
operator on an interactive terminal, pulls the update and syncs dependencies in place.

| Property           | Value |
|--------------------|-------|
| Label              | `consortium.plugins.auto_updater_plugin` |
| Extension path     | `plugins/auto_updater` |
| Enabled by default | No |
| Autostart          | Yes (runs once during server startup) |

## Behavior

During `on_running`, the plugin fetches `data/release.json` from the repository's default
branch (`https://raw.githubusercontent.com/not-sekiun/Consortium/HEAD/data/release.json`)
and compares its version against `services.release_service.release` using PEP 440 version
ordering (so `0.1.0a1` is older than `0.1.0`). Release dates are displayed for context only
and are not used for comparison because development builds do not set one.

If a newer release is available, the plugin logs both versions and prompts on the terminal:

```text
Update the framework automatically? [y/N]:
```

- An empty answer, `Ctrl+C`, or `Ctrl+D` declines the update; unrecognized input re-prompts.
- Without an interactive TTY, the plugin skips the prompt and logs manual update commands.
- Before prompting, the plugin verifies that both `git` and `uv` are available on `PATH`.

When confirmed, the plugin runs the following commands in the project root
(`services.paths_service.consortium_root`):

1. `git pull --ff-only`
2. `uv sync --all-packages --inexact` (`--inexact` preserves opt-in dependency groups such
   as `docs` or `harness`)

Both commands run asynchronously without blocking the server. `git` is invoked with
credential prompting disabled so pulls requiring authentication fail rather than hanging.
Stopping the plugin while a command is running terminates the subprocess.

On success, the plugin instructs the operator to restart the server manually; it never
restarts the server process automatically. Any error (network timeout, invalid release
JSON, missing `git`/`uv`, or non-zero command exit) is recorded via `event_logger.failure`
and stops the update sequence.

## Enabling and usage

Enable the plugin and start the server from an interactive terminal:

```shell
uv run consortium.py extension enable plugins/auto_updater
```

Leave this plugin disabled when running the server detached, in a container, or under a
service manager without a TTY. Automatic updates require a git checkout with `git` and `uv`
on `PATH`.

## Notes

- The plugin has no `pyproject.toml` and uses core dependencies only, so enabling it does
  not modify the tracked workspace `pyproject.toml` or `uv.lock` (which would cause a
  fast-forward pull to fail).
- `git pull --ff-only` updates the currently checked-out branch from its upstream and
  refuses to merge if the checkout has local commits or a dirty working tree.
