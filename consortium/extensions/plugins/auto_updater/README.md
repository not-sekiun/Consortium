# Auto Updater Plugin

Checks whether a newer Consortium release has been published and, if the user agrees,
pulls it and installs its dependencies in place.

- Label: `consortium.plugins.auto_updater_plugin`
- Autostart: yes (runs once during server startup)
- Enabled by default: no

## What it does

On `on_running` the plugin fetches `data/release.json` from the GitHub repository's
default branch (`https://raw.githubusercontent.com/not-sekiun/Consortium/HEAD/data/release.json`)
and compares its version against `services.release_service.release`. Versions are
compared as PEP 440 versions, so `0.1.0a1` is older than `0.1.0`; the release date is
only shown, never compared, because development builds have none.

If the published release is newer, the plugin prints both releases to the event log and
prompts on the terminal:

```
Update the framework automatically? [y/N]:
```

An empty answer, Ctrl-C or Ctrl-D means no, and an unclear answer asks again. Without an
interactive terminal the plugin does not ask; it logs how to update by hand. Answering
yes runs, in the project root (`services.paths_service.consortium_root`):

1. `git pull --ff-only`
2. `uv sync --all-packages --inexact` (inexact, so packages from opt-in dependency groups
   such as `docs` or `harness` stay installed)

Both commands run as subprocesses without blocking the server. `git` is told not to
prompt for credentials, so a pull that needs them fails instead of hanging. If the plugin
is stopped mid-command, the command is killed. `git` and `uv` are checked before
anything is asked, so an update is never pulled without a way to install it.

On success the plugin asks you to restart the server (CTRL-C) to run the new release; it
never restarts the process itself.

Any failure (unreachable or slow release file, a response that is not a valid release, a
version that cannot be compared, `git` or `uv` missing from `PATH`, or a non-zero exit
from either command, whose output is included) is logged via `event_logger.failure`, and
the plugin stops without running the remaining steps.

## Usage

Enable it in `manifest.json`:

```json
{
    "entry_point": "plugin:Plugin",
    "enabled": true,
    "type": "plugin"
}
```

Then start the server from an interactive terminal. The prompt requires a TTY, so leave
this plugin disabled when the server runs detached or under a service manager. The
update itself requires the install to be a git checkout with `git` and `uv` on `PATH`.

## Notes

- The plugin has no `pyproject.toml`: everything it uses is a core dependency, so
  enabling it does not add a workspace member or change the tracked `pyproject.toml` and
  `uv.lock` (which would make the fast-forward pull fail).
- `git pull --ff-only` updates the branch you have checked out from its upstream. It
  refuses a checkout with local commits instead of merging; update manually in that
  case. It also fails on a dirty working tree.
