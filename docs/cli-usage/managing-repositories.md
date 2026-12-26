# Managing Repositories

`consortium repo` inspects and maintains the server's resource repositories, `assets`,
`artifacts` and `payloads`, under `data/server/`. Resource bytes are stored on disk under
each repository directory (alongside a `.gitkeep` placeholder that keeps the directory
tracked in Git), while repository metadata is stored in the server's SQL database.

```shell
uv run consortium.py repo                      # interactive browser
uv run consortium.py repo browse assets        # browser opened on one repository
uv run consortium.py repo list assets --json   # direct command
uv run consortium.py repo list -s server.yaml  # explicit server configuration
```

Pass an optional repository name (`assets`, `artifacts` or `payloads`) to `repo browse` to
open the browser directly on that repository.

!!! warning
    `repo` edits the repository files and SQL metadata directly. A running server does not
    see the changes in its in-memory index until it restarts. Like
    [`account`](managing-accounts.md#which-database-is-used), `repo` requires a
    persistent database. `CONSORTIUM_DATABASE_URL` takes precedence over the file
    selected with `-s` / `--server-config`.

## Entries

Every file or directory in a repository has one of three statuses:

| Status      | Meaning                                                              |
|-------------|----------------------------------------------------------------------|
| `tracked`   | Recorded in the SQL database and present on disk.                    |
| `missing`   | Recorded in the SQL database, but its file is gone from disk.        |
| `untracked` | Present on disk, but not recorded in the SQL database.               |

A missing entry stays in the repository until you delete it. The server logs a warning
for each one when it starts, and downloading one fails. If the file comes back, for
example because its drive is mounted again, the entry is `tracked` again. To remove
missing entries, find them with `repo list <repository> --status missing` and pass their
IDs to `repo delete`.

Resources are stored on disk under their bare resource ID, with no extension. A resource's
name, extension included, lives only in its metadata, and is the name it is served,
downloaded and exported under.

Commands select a tracked or missing entry by its resource ID or an unambiguous prefix of it.
Untracked entries have no ID, so they are selected with `--untracked <path>`, a path relative
to the repository directory. Paths that are absolute, contain `..`, or resolve outside the
repository are rejected.

## Listing and inspecting

```shell
uv run consortium.py repo list [--json]
uv run consortium.py repo list <repository> [--status tracked|missing|untracked] [--json]
uv run consortium.py repo show <repository> <id> [--json]
uv run consortium.py repo show <repository> --untracked <path> [--json]
```

`repo list` with no repository summarizes all three: tracked, missing and untracked counts
and total size. With a repository it lists that repository's entries.

`repo show` prints an entry's metadata: resource ID, name, description, whether it is a
directory, size, timestamps and the repository-specific `data` field. It also computes the
entry's MD5 checksum fresh from disk, rather than trusting a stored one. Untracked entries
have no metadata, so only their on-disk facts are shown.

## Opening and exporting

```shell
uv run consortium.py repo open <repository> <id>
uv run consortium.py repo export <repository> <id> --to <directory> [--overwrite] [--json]
```

Both accept `--untracked <path>` in place of an ID.

`repo export` copies the entry into `<directory>` under its metadata name, so it lands as the
file it would have downloaded as. It refuses to replace an existing file unless you pass
`--overwrite`. Only the last part of a name is used, and a name with no usable last part
falls back to the resource ID, so a name containing path separators or `..` cannot write
outside `<directory>`. Characters that cannot be in a file name are left out, and ones that
do not show are spelled out: one that reverses the text after it becomes `u202e`.

`repo open` exports the entry to a new temporary directory and opens that copy in the
platform's default application (`os.startfile` on Windows, `open` on macOS, `xdg-open` on
Linux). The copy gives the platform a file extension to choose an application by. It is left
in place, because the viewer may still be reading it, and its path is printed.

## Deleting entries

```shell
uv run consortium.py repo delete <repository> <id> [<id> ...] [--yes] [--dry-run] [--json]
uv run consortium.py repo delete <repository> --untracked <path> [--yes] [--dry-run] [--json]
```

Deleting a tracked entry removes its file and its SQL metadata record. Deleting a
missing entry removes only its stale metadata. Deleting an untracked path removes it from
disk. Pass either IDs or `--untracked` paths, not both.

## Clearing a repository

```shell
uv run consortium.py repo clear <repository> [--include-untracked] [--yes] [--dry-run] [--json]
```

`repo clear` deletes every tracked and missing entry. `--include-untracked` also deletes
untracked files. `.gitkeep` is always kept.

`delete` and `clear` ask for confirmation first, defaulting to **No**. Pass `--yes` to skip
the prompt; without a terminal, `--yes` or `--dry-run` is required.
