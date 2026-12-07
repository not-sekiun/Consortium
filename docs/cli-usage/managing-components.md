# Managing Components

`consortium component` manages the framework components under `consortium/components/`:
plugins, event hooks, listener profiles and agent profiles. It scaffolds new components,
installs existing ones, enables and disables them, shows their details and uninstalls them.

```shell
uv run consortium.py component                 # interactive browser
uv run consortium.py component list --json     # direct command
```

Component commands work on files only. They never open the database, and apart from
`show --load` they never import component code.

## Identifying components

Commands take a component's path relative to `consortium/components/`, such as
`plugins/example` or `listeners/consortium/http`, or its short name when that is
unambiguous. An ambiguous short name lists the matches and exits with code `2`.

Types are written `plugin`, `event-hook`, `listener` and `agent`.

## How components are discovered

Each type directory (`plugins/`, `event_hooks/`, `listeners/`, `agents/`) is searched
recursively for `manifest.json` files. A manifest needs `entry_point` and `enabled`, and may
declare its type with an optional `"type"` field. A manifest without `"type"` takes its type
from the directory it is in, so older manifests keep working. A manifest whose `"type"`
contradicts its directory is invalid.

Manifests that cannot be parsed or fail validation are listed with the state **invalid**
rather than hidden, so you can find and fix or uninstall them.

## Listing and inspecting

```shell
uv run consortium.py component list [--type <type>] [--state enabled|disabled|invalid] [--json]
uv run consortium.py component show <component> [--load] [--json]
```

`show` reports what the manifest says: type, directory, entry point and whether the
component is enabled. `--load` also imports the component's entry-point class and shows its
metadata (label, name, description, version, compatible framework version, authors and
component dependencies). Only `--load` imports component code, so use it only for components
you trust.

## Enabling and disabling

```shell
uv run consortium.py component enable <component> [<component> ...] [--dry-run] [--json]
uv run consortium.py component disable <component> [<component> ...] [--dry-run] [--json]
```

These change only the `"enabled"` field in each manifest, written atomically, and leave every
other field as it was. Enabling a component that is already enabled, or disabling one that is
already disabled, succeeds without changing anything.

This is manifest configuration, not runtime state: a running server picks up the change the
next time it loads components. The messages say so, for example
`Enabled plugins/example in its manifest.`

## Creating a component

```shell
uv run consortium.py component create <type> <name> [options] [--dry-run] [--json]
uv run consortium.py component create --interactive
```

`create` scaffolds a ready-to-edit project in `consortium/components/<type directory>/<folder>/`.
The folder name is derived from `<name>`: runs of non-word characters become `_` and the
result is lowercased. `create` never overwrites an existing directory.

| Option                                   | Default    | Description                                                                 |
|------------------------------------------|------------|-----------------------------------------------------------------------------|
| `--label`                                |            | The component's label.                                                      |
| `--description`                          |            | The component's description.                                                |
| `--version`                              | `0.1.0`    | The component's version.                                                    |
| `--compatible-framework-version`         | `>=<release>` | The framework versions the component supports (defaults to the current release in `data/release.json`). |
| `--author`                               |            | An author; repeat for several.                                              |
| `--dependency`                           |            | A Python dependency to add to `pyproject.toml` with `uv add --no-sync`; repeat for several. |
| `--event-type`                           |            | Event hooks only: an `EventType` name to subscribe to; repeat for several.  |
| `--autostart`                            | off        | Plugins only: start the plugin automatically with the server.               |

Every component gets an `__init__.py`, a `README.md` and a `manifest.json` with
`"enabled": true`, its `"type"` and the right entry point. A `pyproject.toml` is added only
when you pass `--dependency`, and the dependencies are recorded with `uv add --no-sync`
inside staging without creating a nested virtual environment. The module files depend on the
type:

| Type        | Generated module files                                     | Manifest entry point                 |
|-------------|------------------------------------------------------------|--------------------------------------|
| `plugin`    | `plugin.py`                                                | `plugin:Plugin`                      |
| `event-hook`| `event_hook.py`                                            | `event_hook:EventHook`               |
| `listener`  | `listener_type.py`, `listener_template.py`, `listener.py`  | `listener_template:ListenerTemplate` |
| `agent`     | `agent_type.py`, `agent_generator.py`, `agent_template.py` | `agent_template:AgentTemplate`       |

The project is built in a staging directory and moved into place only once it is complete,
so a failed `create` never leaves a half-written component behind.

## Installing a component

```shell
uv run consortium.py component install <source> [options] [--dry-run] [--json]
uv run consortium.py component install --interactive
```

`install` copies existing component projects into the components tree. A component project
is any directory containing a `manifest.json`.

| Option           | Description                                                                                                         |
|------------------|---------------------------------------------------------------------------------------------------------------------|
| `--source-kind`  | `local`, `git` or `archive`. Detected when omitted: see below.                                                      |
| `--type`         | The component type, for manifests that omit `"type"`. A manifest that declares a different type is rejected.        |
| `--select`       | When the source contains several projects, install the one at this relative path; repeat for several.               |
| `--all`          | Install every project in the source.                                                                                |
| `--name`         | The destination folder name. Defaults to the source folder name.                                                    |
| `--ref`          | Git sources only: the branch or tag to check out.                                                                   |
| `--allow-invalid`| Install even if the manifest fails validation.                                                                      |

When `--source-kind` is omitted, a source starting with `git@` or `ssh://`, or ending in
`.git`, is cloned with git. An `http://` or `https://` URL ending in `.zip`, `.tar`, `.tgz`,
`.tar.gz`, `.tar.bz2` or `.tar.xz` is downloaded and extracted. Anything else is treated as a
local directory.

`install` is careful about what it writes:

- It never overwrites anything. An existing destination stops the install.
- Archives whose members use absolute paths, escape the extraction directory with `..`, or
  are symlinks are rejected. Projects containing symlinks or junctions are rejected too.
- VCS and cache artifacts (`.git`, `__pycache__`, `*.pyc`, `.ruff_cache`, `.mypy_cache`,
  `.pytest_cache`) are not copied.
- Each project is staged outside component discovery and moved into place only once it is
  complete. Temporary clones and extracts are always cleaned up.

## Uninstalling a component

```shell
uv run consortium.py component uninstall <component> [<component> ...] [--yes] [--dry-run] [--json]
```

`uninstall` permanently deletes each component's whole directory, including invalid ones. It
asks for confirmation first, defaulting to **No**. Pass `--yes` to skip the prompt; without
a terminal, `--yes` is required.

## Related guides

`create` produces a starting point. The building guides explain each type in depth:

- [Building a Plugin](../framework-api/plugins/building-a-plugin/project-setup.md)
- [Building an Event Hook](../framework-api/event-hooks/building-an-event-hook/project-setup.md)
- [Building a Listener Profile](../framework-api/listeners/building-a-listener-profile/project-setup.md)
- [Building an Agent Profile](../framework-api/agents/agents-overview.md)
