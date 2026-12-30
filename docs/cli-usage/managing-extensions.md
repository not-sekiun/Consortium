# Managing Extensions

`consortium extension` manages the framework extensions under `consortium/extensions/`:
plugins, event hooks, listener profiles, agent profiles and agent handlers. It scaffolds new extensions,
installs existing ones, enables and disables them, shows their details, uninstalls them and
clears the data they stored.

```shell
uv run consortium.py extension                      # interactive browser
uv run consortium.py extension browse --type plugin # browser filtered to one type
uv run consortium.py extension list --json          # direct command
```

Pass `--type <type>` (`plugin`, `event-hook`, `listener`, `agent` or `agent-handler`) to
`extension browse` to open the browser pre-filtered to a single extension type.

Extension commands work on files. Only `uninstall`, `list-data` and `clear-data` open the
database, for [stored data](#clearing-stored-data). Apart from `show --load`, no command
imports extension code.

## Identifying extensions

Commands take an extension's path relative to `consortium/extensions/`, such as
`plugins/example` or `listeners/consortium/http`, or its short name when that is
unambiguous. An ambiguous short name lists the matches and exits with code `2`.

`show`, `enable`, `disable` and `uninstall` also take the path or short name of a
[bundle](#extension-bundles), such as `bundles/acme_status`, which stands for all of its
extensions.

Types are written `plugin`, `event-hook`, `listener`, `agent` and `agent-handler`.

## How extensions are discovered

The whole `consortium/extensions/` directory is searched recursively for `manifest.json`
files, whatever folders they are in, with the same rules the server uses: a directory that
holds a manifest is an extension, and manifests nested inside it are not separate extensions;
hidden directories, `__pycache__` and symlinks are skipped. The extension's type is the
`"type"` field of its manifest (`plugin`, `event-hook`, `listener`, `agent` or
`agent-handler`), which is required: the server will not load an extension without one, so
`list` and `show` report a manifest with no `"type"`, or an unknown one, as **invalid** and
say why.

The folders (`plugins/`, `event_hooks/`, `listeners/`, `agents/`, `handlers/`, `bundles/`) are a
convention that `create` and `install` follow by default. They are never enforced: an
extension in another folder works, and a type that differs from the folder it is in is not
an error.

Manifests that cannot be parsed or fail validation are listed with the state **invalid**
rather than hidden, so you can find and fix or uninstall them.

## Listing and inspecting

```shell
uv run consortium.py extension list [--type <type>] [--state enabled|disabled|invalid] [--json]
uv run consortium.py extension show <extension> [--load] [--json]
uv run consortium.py extension show <bundle> [--json]
```

`list` identifies the bundle each extension belongs to, if any. `show <bundle>` lists its
extensions and their manifest states. `--load` requires an individual extension.

For an extension, `show` reports the type, directory, entry point and whether the extension
is enabled. `--load` also imports the extension's entry-point class and shows its
metadata (label, name, description, version, compatible framework version, authors and
extension dependencies). Only `--load` imports extension code, so use it only for extensions
you trust.

## Enabling and disabling

```shell
uv run consortium.py extension enable <extension-or-bundle> [<extension-or-bundle> ...] [--dry-run] [--json]
uv run consortium.py extension disable <extension-or-bundle> [<extension-or-bundle> ...] [--dry-run] [--json]
```

These change only the `"enabled"` field in each manifest, written atomically, and leave every
other field as it was. Enabling an extension that is already enabled, or disabling one that is
already disabled, succeeds without changing anything.

`list` and `show` report the manifest state. The server reads changes the next time
it loads extensions. A [disabled extension type](../server-usage/server-configuration.md#disabling-extensions)
takes precedence over an enabled manifest, so an extension can show as enabled
here and still be skipped at startup.

## Creating an extension

```shell
uv run consortium.py extension create <type> <name> [options] [--dry-run] [--json]
uv run consortium.py extension create --interactive
```

`create` scaffolds a ready-to-edit project in `consortium/extensions/<type directory>/<folder>/`
(or at `--destination`).
The folder name is derived from `<name>`: runs of non-word characters become `_` and the
result is lowercased. `create` never overwrites an existing directory.

The label defaults to `consortium.<type directory>.<folder>`. `create` refuses a label that
the framework would reject: a label may contain only ASCII letters, digits, `.`, `_` and
`-`, and must start and end with a letter or digit. If `<name>` has other letters, such as
accented ones, pass `--label`.

| Option                                   | Default    | Description                                                                 |
|------------------------------------------|------------|-----------------------------------------------------------------------------|
| `--label`                                | `consortium.<type directory>.<folder>` | The extension's label.                          |
| `--description`                          |            | The extension's description.                                                |
| `--version`                              | `0.1.0`    | The extension's version.                                                    |
| `--compatible-framework-version`         | `>=<release>` | The framework versions the extension supports (defaults to the current release in `data/release.json`). |
| `--author`                               |            | An author; repeat for several.                                              |
| `--dependency`                           |            | A Python dependency to add to `pyproject.toml` with `uv add --no-sync`; repeat for several. |
| `--event-type`                           |            | Event hooks only: an `EventType` name to subscribe to; repeat for several.  |
| `--autostart`                            | off        | Plugins only: start the plugin automatically with the server.               |
| `--destination PATH`                     | `<type directory>/<folder>` | Place the extension at this path instead, relative to `consortium/extensions/` or absolute inside it. Allowed but discouraged. |

Every extension gets an `__init__.py`, a `README.md` and a `manifest.json` with
`"enabled": true`, its `"type"` and the right entry point. A `pyproject.toml` is added only
when you pass `--dependency`, and the dependencies are recorded with `uv add --no-sync`
inside staging without creating a nested virtual environment. The module files depend on the
type:

| Type        | Generated module files                                     | Manifest entry point                 |
|-------------|------------------------------------------------------------|--------------------------------------|
| `plugin`    | `plugin.py`                                                | `plugin:Plugin`                      |
| `event-hook`| `event_hook.py`                                            | `event_hook:EventHook`               |
| `listener`  | `listener_template.py`, `listener.py`                      | `listener_template:ListenerTemplate` |
| `agent`     | `agent_generator.py`, `agent_template.py`                  | `agent_template:AgentTemplate`       |
| `agent-handler` | `agent_handler.py`                                     | `agent_handler:AgentHandler`         |

A generated agent depends on the agent handler `consortium.handlers.<folder>` and does not
load without it. `create agent-handler` with the same name and default label generates that
handler.

`--destination` is refused if the path is outside `consortium/extensions/`, if any part of it is
not a Python package name, or if it is inside another extension. When it is outside the type's
usual folder, `create` prints a note saying so; that is not an error.

The project is built in a staging directory and moved into place only once it is complete,
so a failed `create` never leaves a half-written extension behind.

## Installing an extension

```shell
uv run consortium.py extension install <source> [options] [--dry-run] [--json]
uv run consortium.py extension install --interactive
```

`install` copies existing extension projects into the extensions tree. An extension project
is any directory containing a `manifest.json`. A source can also hold
[bundles](#extension-bundles), each of which is installed as a single project.

| Option           | Description                                                                                                         |
|------------------|---------------------------------------------------------------------------------------------------------------------|
| `--source-kind`  | `local`, `git` or `archive`. Detected when omitted: see below.                                                      |
| `--select`       | When the source contains several projects, install the one at this relative path; repeat for several.               |
| `--all`          | Install every project in the source.                                                                                |
| `--name`         | The destination folder name for a single project. Defaults to the source folder name for an extension or the `name` in `bundle.json` for a bundle. |
| `--destination`  | Place a single extension or bundle at this path instead of its default location, relative to `consortium/extensions/` or absolute inside it. Cannot be combined with `--name`. Allowed but discouraged. |
| `--ref`          | Git sources only: the branch or tag to check out.                                                                   |
| `--allow-invalid`| Allow invalid extension manifests. Each must still declare a valid `"type"`, and `bundle.json` must be valid. |

When `--source-kind` is omitted, a source starting with `git@` or `ssh://`, or ending in
`.git`, is cloned with Git. An `http://` or `https://` URL ending in `.zip`, `.tar`, `.tgz`,
`.tar.gz`, `.tar.bz2` or `.tar.xz` is downloaded and extracted. Anything else is treated as a
local directory.

Each extension manifest must declare a valid `"type"`. For a standalone extension this
determines the default category folder. Bundles default to `bundles/`. `--destination`
follows the same rules as for `create`, including the note when the destination is outside
the usual folder.

`install` is careful about what it writes:

- It never overwrites anything. An existing destination stops the install.
- Archives whose members use absolute paths, escape the extraction directory with `..`, or
  are symlinks are rejected. Projects containing symlinks or junctions are rejected too.
- VCS and cache artifacts (`.git`, `__pycache__`, `*.pyc`, `.ruff_cache`, `.mypy_cache`,
  `.pytest_cache`) are not copied.
- Each project is staged outside extension discovery and moved into place only once it is
  complete. Temporary clones and extracts are always cleaned up.

### Installing dependencies

An extension lists the Python packages it needs in its own `pyproject.toml`. The server
installs missing ones when it starts. To install them ahead of time, run:

```shell
uv sync --all-packages
```

An extension whose dependencies are not installed is not loaded. If one is missing at
runtime, check the server log for the reason, then run the command above and restart the
server.

## Extension bundles

A bundle ships one or more extensions that belong together, such as a plugin and an event
hook that depends on it, as one folder with a `bundle.json` at its root.

```text
acme_status/
├── bundle.json
├── README.md
├── status_hook/
│   ├── manifest.json
│   └── event_hook.py
└── status_plugin/
    ├── manifest.json
    ├── plugin.py
    └── shared.py
```

```json
{
    "name": "acme_status",
    "description": "Tracks agent status and reports changes."
}
```

| Field         | Description                                                                     |
|---------------|---------------------------------------------------------------------------------|
| `name`        | Required. The default folder name for the bundle. Must be a Python package name. |
| `description` | Optional. Shown by `extension show <bundle>`.                                   |

Every extension inside the folder is part of the bundle, so `bundle.json` does not list them.
Each one stays a complete extension with its own manifest, version and settings.

`install` needs no extra options for a bundle, whether the source is a local folder, a Git
repository or an archive:

```shell
uv run consortium.py extension install ./acme_status
uv run consortium.py extension install https://github.com/acme/status.git --ref v1.0
uv run consortium.py extension install https://github.com/acme/status/archive/refs/heads/main.zip
```

The whole folder goes to `consortium/extensions/bundles/<name>/` in one step, so either all
of it is installed or none of it is. `--name` and `--destination` apply to the bundle's folder.
A bundle is refused if any of its extensions is invalid (unless you pass `--allow-invalid`), if
a folder on the way to an extension is not a Python package name, if it contains another
bundle, or if `bundle.json` is next to a `manifest.json`.

A bundle does not declare dependencies. If one of its extensions needs another, list it in
[`extension_dependencies`](../framework-api/framework-api-overview.md#extension-dependencies-on-other-extensions)
as usual: that is what makes the server load them in the right order. Because the folder is
kept whole, extensions of a bundle can also import helpers and constants from each other:

```python
from ..status_plugin.shared import PLUGIN_LABEL, format_status
```

Do not share state this way. The server imports each extension afresh, so two extensions can
end up with separate copies of the same module, with separate variables and classes. Keep the
state on the plugin, and get the running plugin from the services:

```python
plugin = self.services.plugins.get_by_label(PLUGIN_LABEL)
```

## Uninstalling an extension

```shell
uv run consortium.py extension uninstall <extension-or-bundle> [<extension-or-bundle> ...] [--keep-data] [--yes] [--dry-run] [-s PATH] [--json]
```

`uninstall` removes the selected directories and the
[data the extensions stored](#clearing-stored-data). Selecting every extension in a
[bundle](#extension-bundles) also removes the bundle directory and its other files.

| Command                                        | Removes                                               |
|------------------------------------------------|-------------------------------------------------------|
| `uninstall bundles/acme_status`                | The whole bundle.                                     |
| `uninstall bundles/acme_status/status_hook`    | That extension only. The rest of the bundle stays.    |
| `uninstall` with every extension of the bundle | The whole bundle, including any shared files.         |

A bundle that has another bundle in its folder is not removed until you uninstall or move the
inner one.

The command does not check whether another extension needs what you remove. At its next start,
the server skips an extension whose dependency is missing, or that imports from one that is
gone, and logs the reason.

`uninstall` permanently deletes each extension's whole directory, including invalid ones. It
asks for confirmation first, defaulting to **No**. Pass `--yes` to skip the prompt (or
`--dry-run` to preview without deleting); without a terminal, `--yes` or `--dry-run` is
required.

To upgrade an extension, uninstall it with `--keep-data` and install the new version. The new
version finds the data as long as its label is the same.

## Clearing stored data

```shell
uv run consortium.py extension list-data [-s PATH] [--json]
uv run consortium.py extension clear-data <label> [<label> ...] [--yes] [--dry-run] [-s PATH] [--json]
```

Extensions can [store data](../framework-api/persisting-extension-data.md) in the server's
database, under their label. `list-data` lists the labels that have stored data, including
those of extensions that are no longer installed. `clear-data` permanently deletes everything
stored under the labels you name, and leaves the extensions installed. It asks for
confirmation first, like `uninstall`.

`uninstall` clears the data of what it removes too, and its confirmation names the labels. It
keeps the data:

- With `--keep-data`.
- If another installed extension has the same label.
- If it cannot read the label of an installed extension, whether or not that is the one you
  remove: the data may belong to it. This happens when an extension is invalid, or its class
  does not set `label` once, to a plain string. `uninstall` then tells you which extension it
  is. Find the label with `list-data` and clear it with `clear-data`.

If the configured database cannot be opened, `uninstall` stops before it removes anything.
Pass `--keep-data` to uninstall anyway.

The commands use the database in the server configuration file, `data/server/server_config.yaml`
unless you pass `-s`. The `CONSORTIUM_DATABASE_URL` environment variable overrides both, so
check it before you clear data. They do not clear tables that an extension created itself through
[the raw engine](../framework-api/persisting-extension-data.md#the-raw-engine).

Stop the server first. A running server keeps its extensions loaded until it restarts, so they
can store data again.

## Related guides

`create` produces a starting point. The building guides explain each type in depth:

- [Building a Plugin](../framework-api/plugins/building-a-plugin/project-setup.md)
- [Building an Event Hook](../framework-api/event-hooks/building-an-event-hook/project-setup.md)
- [Building a Listener Profile](../framework-api/listeners/building-a-listener-profile/project-setup.md)
- [Building an Agent Profile](../framework-api/agents/agents-overview.md)
- [Building an Agent Handler](../framework-api/agents/building-an-agent-profile/agent-handler.md)
