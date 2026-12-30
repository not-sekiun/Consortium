# Managing Stages

**Stages** are hosted delivery configurations backed by an existing
[payload](managing-payloads.md) or [asset](managing-assets.md). Listeners with staging
enabled (as well as agent capabilities and hooks) serve a stage by its opaque key or
stage ID, enforcing enabled state, allowed listener restrictions, and optional download
limits.

A listener only serves stages when it has staging turned on. The bundled HTTP listener
does so through its `enable_staging` option, and serves each stage under the URL prefixes
in `staging_url_path_prefixes` (`/stage` by default). Set these options when you create
the listener from its template; see
[Using Listener Templates](../listeners/using-listener-templates.md).

See [Staging](../../framework-api/agents/staging.md) for how stages relate to listeners
and agent sessions, how to implement staging in extensions, and what counts as a
download.

The `stage` command is available in every connected interpreter under the
**Resource Management Commands** group in `help`.

## Stage commands

Every stage operation is a sub-command of `stage`:

| Command                                        | Description                                                               |
|------------------------------------------------|---------------------------------------------------------------------------|
| `stage list`                                   | List all hosted stages                                                    |
| `stage info <stage_id>`                        | Show full metadata for a hosted stage                                     |
| `stage create <source_type> <resource_id>`     | Create a stage backed by an existing payload or asset                     |
| `stage upload <path>`                          | Upload a local file or directory as an asset and register it as a stage   |
| `stage update <stage_id>`                      | Update a stage's metadata, key, listeners, download limit, or state       |
| `stage delete <stage_id>`                      | Delete a hosted stage                                                     |

Sub-command names, stage IDs, and backing payload or asset IDs tab complete. `stage
upload` completes against local file paths. Each sub-command carries its own help:

```text
stage --help           # list the available sub-commands
stage update --help    # show the arguments and examples for one sub-command
```

## Creating a stage

`stage create <source_type> <resource_id>` registers a hosted stage backed by an
existing `payload` or `asset` (case-insensitive):

```text
stage create payload 123e4567-e89b-12d3-a456-426614174000
stage create asset 123e4567-e89b-12d3-a456-426614174000 -k tools/helper.bin -m 3
stage create payload 123e4567-e89b-12d3-a456-426614174000 -n drop1 -d "phishing payload" \
  -l 223e4567-e89b-12d3-a456-426614174000 --disabled --stage-data '{"campaign": "q4"}'
```

Options supported by `stage create`:

- `-k`, `--key`: Optional unique opaque locator for addressing this stage (for example
  `win-x64` or `static/app.bin`). It can be at most 2048 bytes of UTF-8.
- `-n`, `--name`: Display name for the stage (the server generates one if omitted).
- `-d`, `--description`: Description for the stage.
- `-l`, `--allowed-listener-id`: Listener ID permitted to serve the stage (repeatable).
  Omit to allow any staging-enabled listener.
- `-m`, `--max-downloads`: Positive delivery cap before the stage becomes `EXHAUSTED`.
- `--disabled`: Create the stage in the `DISABLED` state.
- `--stage-data`: Optional JSON object of free-form stage metadata.

## Uploading and staging a local file or directory

`stage upload <path>` uploads a local file or directory to the assets repository and
immediately registers it as a hosted stage backed by that asset:

```text
stage upload ./beacon.exe
stage upload ./beacon.exe -k win-x64 -m 1 -d "one-shot stage"
stage upload ./bundle_dir -n bundle -l 223e4567-e89b-12d3-a456-426614174000
```

It accepts the same stage configuration flags as `stage create` (`-k`, `-n`, `-d`, `-l`,
`-m`, `--disabled`, `--stage-data`). When `-n`/`--name` is omitted, both the uploaded
asset and the stage take the file or directory name.

If the asset upload succeeds but stage creation fails (for example due to a duplicate
key), the uploaded asset remains stored in the repository and its resource ID is printed
so you can register it with `stage create asset <resource_id>` without re-uploading.

## Inspecting, updating, and deleting stages

Use `stage list` (or `stage list --full-id`) to view all stages and `stage info
<stage_id>` to inspect status, download counts, allowed listeners, timestamps, and
`stage_data`:

```text
stage list
stage info 123e4567-e89b-12d3-a456-426614174000
```

The status of a stage is one of:

| Status             | Meaning                                                                |
|--------------------|------------------------------------------------------------------------|
| `ACTIVE`           | The stage can be delivered                                             |
| `DISABLED`         | The stage was disabled, and is not delivered until it is enabled       |
| `EXHAUSTED`        | The stage has reached its download limit                               |
| `RESOURCE_MISSING` | The backing payload or asset was deleted, or its files are not on disk |

`RESOURCE_MISSING` is shown even when the stage is also disabled or exhausted. If the
payload or asset was deleted, delete the stage and create a new one: a stage cannot be
pointed at another resource.

`stage update <stage_id>` updates only the fields you pass. For nullable fields, pass
the corresponding `--clear-*` flag to remove the current value:

```text
stage update 123e4567-e89b-12d3-a456-426614174000 -n "New name" -k new-key
stage update 123e4567-e89b-12d3-a456-426614174000 --clear-key --clear-max-downloads
stage update 123e4567-e89b-12d3-a456-426614174000 --clear-allowed-listeners
stage update 123e4567-e89b-12d3-a456-426614174000 --disable
stage update 123e4567-e89b-12d3-a456-426614174000 --reset-download-count --enable
```

Delete a stage when it is no longer needed (deleting a stage leaves its backing payload
or asset untouched):

```text
stage delete 123e4567-e89b-12d3-a456-426614174000
```

## Persistence

Stages are stored in the server's database, so a stage, its key and its download count
survive a server restart. With an [in-memory database](../../server-usage/server-configuration.md)
they are lost when the server exits.

- A listener gets a new ID each time it is created, also when it is created again at
  startup. A stage that is limited to certain listeners therefore refuses every listener
  after a restart, until you update its allowed listeners with `stage update`.
- A download counts as soon as the server starts to prepare it. If the server crashes
  before the delivery is ready, it stays counted.
