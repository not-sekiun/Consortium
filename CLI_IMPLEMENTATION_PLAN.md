# Consortium Unified CLI Implementation Plan

Status: Approved. Ready for phased implementation.

## 1. Goals and Locked Decisions

Consolidate the server launcher, client launcher, local component management (`scripts/manage_components.py`), local repository management (`scripts/manage_repository.py`), and upcoming DB-backed user account management into a single `consortium.cli` package.

Locked design decisions:

1. **Strictly singular top-level commands**: `server`, `client`, `component`, `repo`, `account`.
2. **Direct service composition**: Obtain server services directly through `build_server_services()` in `consortium/server/server_services.py` (no factored sub-builders).
3. **Password input**: Support masked TTY prompts, `--password-stdin`, and `--password <value>` (document the shell-history and process-list exposure hazard for `--password` rather than blocking it).
4. **Strictly CRUD for `account`**: `list`, `show`, `create`, `update`, `passwd`, `delete`, plus interactive browsing. No import/export/seeding helpers.
5. **Delete migrated scripts outright**: Remove `scripts/manage_components.py` and `scripts/manage_repository.py` once their replacements land (no legacy forwarding wrappers). Keep `scripts/install.sh`, `scripts/install.ps1`, and `scripts/generate_distilled_mitre_attack_data.py` in `scripts/`.
6. **Two-phase rollout**:
   - **Phase 1**: Migrate everything safe to ship immediately (CLI scaffold, `server`, `client`, shared UI, `component`, `repo`, script deletion).
   - **Phase 2**: Add `account` once `UserAccountsService` finishes migrating to `UserAccountsDatabase`.

---

## 2. Entry Points and Command Surface

### Entry points

Move all top-level argument parsing out of root `consortium.py` into `consortium/cli/main.py`, keep `consortium.py` as a thin forwarder, and add `consortium/__main__.py`. Both invocations work identically:

```powershell
uv run consortium.py <command> [args...]
uv run python -m consortium <command> [args...]
```

Creating an installable `[project.scripts]` console entry point in `pyproject.toml` remains a separate packaging change.

### Top-level command tree

Root help (`consortium` or `consortium --help`) presents five commands grouped by role:

```text
Run:
  server      Start the Consortium server
  client      Start the Consortium interactive client

Manage:
  component   Manage local framework components
  repo        Manage local server repositories (assets, artifacts, payloads)
  account     Manage server user accounts (added in Phase 2)
```

### Dual-mode invocation rules

| Invocation | Behavior |
|---|---|
| `consortium` | Compact root help with examples |
| `consortium server [opts]` | Start server (unchanged flags: `-s`, `-l`, `-d`, `-r`) |
| `consortium client [opts]` | Start client REPL (unchanged flags: `-c`, `-l`, `-d`) |
| `consortium <manage-group>` | Open that domain's interactive browser |
| `consortium <manage-group> browse [...]` | Open that domain's interactive browser explicitly |
| Complete direct subcommand | Execute directly and exit |
| Incomplete direct subcommand | Exit 2 with usage error (never silently open a wizard) |
| Explicit `--interactive` on `create` / `install` | Launch guided interactive form |
| Interactive browser or `--interactive` without a TTY | Exit 2 with message pointing to direct commands |

### `consortium server` and `consortium client`

Exact existing flags preserved:

```text
consortium server [-s/--server-config <path>] [-l/--logging-config <path>] [-d/--debug] [-r/--reload]
consortium client [-c/--client-config <path>] [-l/--logging-config <path>] [-d/--debug]
```

Lazy imports stay strictly enforced so headless server environments never import client or interactive UI dependencies. `format_argparse_epilog` moves from `consortium.client.utils.formatter_utils` into `consortium.cli` (or is shared without importing client runtime modules).

### `consortium component` (Phase 1)

Public types: `plugin`, `event-hook`, `listener`, `agent`.
Identifiers: path relative to `consortium/components/` (for example `plugins/example`, `listeners/consortium/http`) or unambiguous short name. Ambiguous names list matches and exit 2.

```text
consortium component
consortium component browse [--type <type>]
consortium component list [--type <type>] [--state enabled|disabled|invalid] [--json]
consortium component show <component> [--load] [--json]
consortium component enable <component> [...] [--dry-run] [--json]
consortium component disable <component> [...] [--dry-run] [--json]
consortium component create <type> <name> [metadata/type options...] [--dry-run] [--json]
consortium component create --interactive
consortium component install <source> [--source-kind local|git|archive] [--type <type>]
    [--select <relative-path> ...] [--all] [--name <name>] [--ref <ref>]
    [--allow-invalid] [--dry-run] [--json]
consortium component install --interactive
consortium component uninstall <component> [...] [--yes] [--dry-run] [--json]
```

Key contracts:
- Normal discovery, `list`, `show`, `enable`, `disable`, `create`, `install`, and `uninstall` never import component code or open a database connection. Only `show --load` imports component classes to inspect runtime metadata.
- Add optional `"type"` field to component `manifest.json` and update all four server component loader schemas compatibly; legacy manifests without `"type"` continue working via their containing directory.
- `enable` / `disable` atomically update only `"enabled"`, preserving all other manifest fields; already-matching state is a successful no-op (exit 0).
- Messages explicitly distinguish manifest configuration from runtime state (for example `Enabled plugins/example in its manifest.`).
- `create` renders packaged templates in staging, writes typed manifests through the shared JSON writer, places directories atomically without overwriting existing targets, and adds requested Python dependencies via `uv add`.
- `install` validates archive paths and symlinks, excludes VCS/cache artifacts, stages complete directories outside loader discovery, and refuses existing destinations without silent overwrite.

### `consortium repo` (Phase 1)

Repositories: `assets`, `artifacts`, `payloads`.
Identifiers: full resource UUID or unambiguous prefix for tracked resources; `--untracked <relative-path>` for untracked entries inside the selected repository.

```text
consortium repo
consortium repo browse [<repository>]
consortium repo list [--json]
consortium repo list <repository> [--status tracked|missing|untracked] [--json]
consortium repo show <repository> (<id> | --untracked <path>) [--json]
consortium repo open <repository> (<id> | --untracked <path>)
consortium repo export <repository> (<id> | --untracked <path>) --to <dir> [--overwrite] [--json]
consortium repo delete <repository> (<id> [...] | --untracked <path>) [--yes] [--dry-run] [--json]
consortium repo clear <repository> [--include-untracked] [--yes] [--dry-run] [--json]
```

Key contracts:
- Tracked resource listing, inspection, and deletion go through `RepositoryService` (`load_repository_metadata(reconcile=False)`, `get_all_resources()`, `get_resource_by_resource_id()`, `delete_resource_by_resource_id()`); there is no second metadata parser or checksum calculator in `consortium.cli`.
- Read-only inspection passes `reconcile=False` so it never creates `.repository.json` or drops missing-on-disk records. Corrupt metadata surfaces as a clear error rather than an empty index.
- Untracked entry discovery, `export` / `open` (with explicit `--overwrite`; `--yes` never authorizes overwriting), and UUID-prefix matching live as small helpers in `consortium/cli/operations/repositories.py`.
- `clear` deletes all tracked/missing resources via `RepositoryService`; `clear --include-untracked` also removes untracked files on disk while preserving `.gitkeep` and `.repository.json`.
- While repositories remain JSON-backed (before the upcoming SQL migration), document the hazard that offline CLI edits do not update a running server's in-memory index; do not build throwaway JSON file-locking machinery.

### `consortium account` (Phase 2)

Target selector: `<account>` accepts either exact `username` or UUID / unambiguous UUID prefix.
Config flag: `-s / --server-config <path>` (defaults to `data/server/server_config.json`, matching `consortium server`).

```text
consortium account [-s <server_config>]
consortium account browse [-s <server_config>]
consortium account list [-s <server_config>] [--role <role>] [--json]
consortium account show <account> [-s <server_config>] [--permissions] [--json]
consortium account create <username> [-s <server_config>] [--role <role>]
    [--password <pw> | --password-stdin] [--dry-run] [--json]
consortium account create --interactive [-s <server_config>]
consortium account update <account> [-s <server_config>]
    [--username <new>] [--role <new>] [--password <pw> | --password-stdin]
    [--yes] [--dry-run] [--json]
consortium account passwd <account> [-s <server_config>] [--password <pw> | --password-stdin] [--json]
consortium account delete <account> [...] [-s <server_config>] [--yes] [--dry-run] [--json]
```

Key contracts:
- **Secret redaction**: Passwords are never printed in `list`, `show`, interactive detail panes, or `--json` responses.
- **Password input**:
  - `--password` and `--password-stdin` are mutually exclusive.
  - On `create` and `passwd`, if neither password flag is given in a TTY, prompt with masked input + confirmation. In a non-TTY without a password flag, exit 2 with a clear error pointing to `--password-stdin` or `--password`.
  - Document in help and docs that `--password` can expose secrets via shell history and process listings, and recommend `--password-stdin` or interactive prompting.
- **Role validation**: Roles are validated against `AuthorizationService` loaded from `data/server/role_permissions.json` (so custom roles work automatically). `--permissions` on `show` displays the role's effective permissions.
- **Last-admin safety**: Deleting or demoting the last remaining `ADMIN` account prints a clear warning and requires confirmation (or `--yes` in non-interactive mode).
- **Live-server session caveat**: Document and emit a concise stderr note on `delete` or role `update` explaining that offline CLI changes persist to the database immediately, but active in-memory sessions on an already-running server are not revoked until those sessions move to the database, expire, or the server restarts (or the change is performed through the REST API).

---

## 3. Shared UI, UX, and Automation Standards

### Shared interactive widgets (`consortium/cli/ui/`)

Replace the duplicated inline `prompt_toolkit` + `rich` widget code in `scripts/manage_components.py` and `scripts/manage_repository.py` with one shared UI module using existing dependencies (`prompt_toolkit`, `rich`):

- **Theme (`ui/theme.py`)**: One `MENU_STYLE`, consistent status badges (`enabled`/`disabled`/`invalid`, `tracked`/`missing`/`untracked`, role tags), pointer glyph, and danger prompt styling.
- **Widgets (`ui/widgets.py`)**:
  - `select_one`, `select_many`, `confirm` (with `danger=True` defaulting to `No`), `prompt_text`, `prompt_password` (masked, optional confirmation).
  - Persistent scrollable list browser with breadcrumb, live `/` search, filter tabs (`Tab`), multi-select (`Space`), detail view (`Enter`), action menu (`a`), and refresh (`r`).
- **Unified keymap across all browsers**:
  ```text
  Up/Down   Move          /       Search
  Enter     Details       a       Actions
  Space     Select        r       Refresh
  Tab       Filter        Esc     Back
  Ctrl+C    Cancel / exit
  ```
- **Stateless data, stateful view**: Browsers preserve only presentation state (cursor, scroll offset, filter, search query, selected IDs). Every detail open, refresh, and post-action reload re-reads current local manifests or re-queries the server service. No DB session or mutable entity stays open across interactive prompts.
- **Automation discoverability**: After an interactive mutation succeeds, display a compact result line and the equivalent direct command (with passwords redacted for `account` mutations) so users can copy it into scripts.

### Output, errors, and exit codes (`consortium/cli/output.py`)

Common flags where applicable:
- `--json`: Structured envelope on stdout:
  ```json
  {
    "ok": true,
    "result": {},
    "errors": []
  }
  ```
- `--yes`: Auto-confirm destructive prompts (never selects unspecified targets, allows invalid manifests, or enables `--overwrite`).
- `--dry-run`: Preview planned mutations without writing.
- `--verbose`: Emit operational diagnostics to stderr.

Exit codes:
- `0`: Success (including idempotent no-ops).
- `1`: Operation failure or batch partial failure.
- `2`: Usage error, ambiguous/missing target, missing confirmation in non-TTY, or interactive command in non-TTY.
- `130`: User cancellation (`Ctrl+C`).

Stdout carries only primary output (tables/summaries or `--json`). Diagnostics, warnings, and `--verbose` logs go to stderr.

---

## 4. Architecture and `build_server_services()` Integration

### Package layout

```text
consortium/
├── __main__.py                    # python -m consortium -> cli.main:main
└── cli/
    ├── __init__.py
    ├── main.py                    # Top-level argparse + lazy command dispatch
    ├── context.py                 # Paths, config loading, quiet logging, lazy build_server_services()
    ├── output.py                  # Rich renderers, JSON envelope, error translation, exit codes
    ├── commands/
    │   ├── __init__.py
    │   ├── server.py
    │   ├── client.py
    │   ├── component.py
    │   ├── repo.py
    │   └── account.py             # Phase 2
    ├── ui/
    │   ├── __init__.py
    │   ├── theme.py
    │   ├── widgets.py
    │   ├── component_browser.py
    │   ├── repo_browser.py
    │   └── account_browser.py     # Phase 2
    ├── operations/
    │   ├── __init__.py
    │   ├── components.py
    │   ├── manifests.py
    │   ├── installation.py
    │   ├── scaffolding.py
    │   ├── repositories.py
    │   └── accounts.py            # Phase 2
    └── templates/                 # Packaged component scaffold templates
```

Layering rules:
- `commands/` and `ui/`: CLI parsing, prompts, confirmations, formatting, exit codes.
- `operations/`: Structured workflows returning typed results and raising typed exceptions. Never print, prompt, or call `sys.exit`.
- `consortium/server/services/`: Authoritative domain and persistence logic for `repo` and `account`.

### Direct `build_server_services()` wiring and four real codebase catches

Inspecting `consortium/server/` surfaced four concrete details that must be handled cleanly:

1. **Expose repository services on `ServerServices`**:
   Today `build_server_services()` constructs the three `RepositoryService` instances inline and passes them only to private `_repository_service` attributes on `AssetsService`, `ArtifactsService`, and `PayloadsService`. Adding `assets_repository_service`, `artifacts_repository_service`, and `payloads_repository_service` as public fields on `ServerServices` (not `ComponentServices`) lets `consortium repo` call `build_server_services()` directly without touching private attributes and without duplicating `RepositoryService(...)` wiring when repos migrate to SQL.

2. **Lazy service construction and `database_engine` handling in `cli.context`**:
   `build_server_services(logging_service, paths_service, database_engine)` requires an `AsyncEngine`, and `AGENTS.md` forbids making required constructor dependencies nullable.
   - `component` commands (except `show --load`) only need `PathsService` and never call `build_server_services()`.
   - `repo` commands (Phase 1, while JSON-backed) call `build_server_services()` with a lightweight disposable engine if no DB URL is configured (since `RepositoryService` does not touch SQL yet) and dispose it on exit.
   - `account` commands (Phase 2, and `repo` once SQL-backed) require a real persistent database and fail loudly if `server_config.database` is `None` or unreachable.

3. **Prevent silent `:memory:` fallback in `consortium/server/database/engine.py`**:
   Currently `get_engine()` and `initialize_database()` silently fall back to `sqlite+aiosqlite:///:memory:` when `connection_string` is `None` or connection setup fails. For CLI write commands, silently falling back to an in-memory database would report success and discard all changes on exit. In Phase 2, parameterize `engine.py` (for example `allow_in_memory_fallback: bool = True` for server compatibility, passed as `False` by CLI) so CLI commands fail loudly with an actionable message when no persistent DB is configured or reachable.

4. **Quiet CLI logging and `server_reloader.py` module launch**:
   - `cli.context` configures `LoggingService` quietly (no stdout sinks, no server log file writes; `--verbose` enables stderr diagnostics only).
   - `consortium/server/server_reloader.py` currently builds subprocess args via `sys.executable.split(" ") + filtered_arguments`, which breaks on executable paths with spaces and does not preserve `python -m consortium` when launched via `consortium/__main__.py`. Fix `server_reloader.py` in Phase 1 to use `[sys.executable, "-m", "consortium", *filtered_args]` (filtering `-r`/`--reload` from `sys.argv[1:]`).

### Async execution boundary

`UserAccountsDatabase` (and the incoming `UserAccountsService` DB methods) are `async`. CLI commands invoke async operations through `asyncio.run(...)` at the operation boundary with an `async with cli_context:` lifecycle that disposes the `AsyncEngine` cleanly on completion. In interactive browsers, each fetch or mutation runs to completion before returning control to `prompt_toolkit`, ensuring no DB session or transaction is ever held open across interactive prompts.

---

## 5. Phased Plan with Reviewable Checkpoints

Every checkpoint is an independently reviewable, tested, pre-commit-clean boundary. Existing entry points remain working after every checkpoint; commands are only advertised in `--help` once implemented.

---

### Phase 1: CLI Package, `component`, and `repo` (Immediate, No Blockers)

#### Checkpoint 1.1: Optional component manifest `type` support
- Add optional `"type"` (`plugin`, `event-hook`, `listener`, `agent`) to all four server component loader manifest schemas and validate declared type against loader directory context while keeping untyped legacy manifests valid.
- Update server component dependency discovery only where needed to accept `"type"`.
- Add manifest compatibility fixtures covering valid typed manifests, legacy untyped manifests, conflicting/unknown types, and entry-point syntax.
- **Review gate**: Existing server component tests pass; new manifest compatibility tests pass; zero changes to existing component `manifest.json` files required.

#### Checkpoint 1.2: Minimal `RepositoryService` non-reconciling load and `ServerServices` exposure
- Add `reconcile: bool = True` to `RepositoryService.load_repository_metadata()` so CLI inspection (`reconcile=False`) never creates `.repository.json` when absent and never drops missing-on-disk records or rewrites metadata, while preserving default server startup reconciliation (`reconcile=True`) and surfacing corrupt metadata errors.
- Expose `payloads_repository_service`, `assets_repository_service`, and `artifacts_repository_service` directly on `ServerServices` (not `ComponentServices`) in `build_server_services()`.
- Keep `RepositoryService` lean and free of throwaway JSON file locking or CLI-only snapshot/export layers ahead of the upcoming SQL repository migration.
- **Review gate**: Tests cover `load_repository_metadata(reconcile=False)` non-mutation, retained missing records, corrupt metadata errors, deleting tracked/missing records without dropping unrelated missing records, and `ServerServices` exposure.

#### Checkpoint 1.3: `consortium.cli` foundation, shared UI primitives, and `server` / `client` migration
- Create `consortium/__main__.py` and `consortium/cli/{__init__,main,context,output}.py`.
- Move `server` and `client` arg parsing and lazy dispatch into `consortium/cli/commands/{server,client}.py`; make root `consortium.py` a thin forwarder; remove `consortium.py`'s import dependency on `consortium.client`.
- Fix `consortium/server/server_reloader.py` so both `consortium.py server -r` and `python -m consortium server -r` work reliably (including paths with spaces).
- Build `consortium/cli/ui/theme.py` and `consortium/cli/ui/widgets.py` (shared inline menus, filterable list browser, confirmation prompts, password prompt widget ready for Phase 2).
- Implement `cli.context` (paths, server config loading, quiet logging, lazy `build_server_services()` + engine disposal) and `cli.output` (tables, JSON envelope, error mapping, exit codes `0/1/2/130`).
- **Review gate**: Both `consortium.py` and `python -m consortium` launch `server` and `client` with full flag parity; `--help` initializes zero runtime services; reloader subprocess test passes; shared UI widgets and output helpers have unit tests.

#### Checkpoint 1.4: Direct `component` commands, scaffolding, and installation
- Implement `consortium/cli/operations/{manifests,components,scaffolding,installation}.py` and packaged `consortium/cli/templates/` (migrating the four scaffolds from `scripts/manage_components.py` and emitting `"type"` in generated manifests).
- Implement `consortium/cli/commands/component.py`: `list`, `show` (and `show --load`), `enable`, `disable`, `create` (+ `--interactive` wizard + `uv add`), `install` (local, git, HTTP archive + `--interactive` wizard + path/symlink safety + staging placement), and `uninstall`.
- **Review gate**: All direct `component` commands work with `--json`, `--dry-run`, `--yes`, idempotent enable/disable, invalid-manifest visibility/uninstall, no implicit component imports, and no DB initialization; all tested in temporary directories with mocked network and `uv add`.

#### Checkpoint 1.5: Direct `repo` commands via `build_server_services()`
- Implement `consortium/cli/operations/repositories.py` and `consortium/cli/commands/repo.py`: `list`, `show`, `open`, `export`, `delete`, `clear` (`--include-untracked`), including `--untracked` selectors and unambiguous ID-prefix resolution.
- Wire tracked resource operations through `cli.context` -> `build_server_services()` -> `ServerServices.{assets,artifacts,payloads}_repository_service` (`load_repository_metadata(reconcile=False)`, `get_all_resources()`, `delete_resource_by_resource_id()`), keeping untracked scanning, export/open copying, and prefix resolution as small helpers in `cli/operations/repositories.py`.
- **Review gate**: All direct `repo` commands work with `--json`, `--dry-run`, `--yes`, `--overwrite`, partial failures, and read-only inspection (no `.repository.json` created or missing records dropped during `list`/`show`).

#### Checkpoint 1.6: Interactive `component` and `repo` browsers + delete legacy scripts
- Implement `consortium/cli/ui/component_browser.py` and `consortium/cli/ui/repo_browser.py` using shared `ui/widgets.py` and the exact same `operations/` functions as direct commands.
- Wire bare `consortium component` / `consortium component browse` and `consortium repo` / `consortium repo browse` (and non-TTY error handling).
- Print equivalent direct command hints after interactive actions.
- Delete `scripts/manage_components.py` and `scripts/manage_repository.py` outright.
- **Review gate (Phase 1 Sign-off)**: Both browsers pass interaction, refresh-after-external-change, cancellation, and non-TTY tests; legacy scripts are removed; full test suite and pre-commit hooks pass.

---

### Phase 2: `account` CLI (Gated on `UserAccountsService` SQL Migration)

**Entry precondition**: `UserAccountsService` is migrated to `UserAccountsDatabase` (async CRUD methods backed by SQLAlchemy, with `user_accounts.json` reduced to initial DB seeding only).

#### Checkpoint 2.1: Strict DB opening in `engine.py` and `cli.context` DB wiring
- Update `consortium/server/database/engine.py` with an explicit opt-out for silent in-memory fallback (preserving existing server behavior while letting CLI demand a persistent database).
- Extend `cli.context` to load `-s / --server-config`, open the persistent DB strictly, call `build_server_services(...)`, call `services.authorization_service.load_server_role_permissions()`, and cleanly dispose the engine on exit.
- **Review gate**: Tests verify that `database: null` or an unreachable DB fails loudly with a clear CLI error (never creating an ephemeral `:memory:` DB), and that valid SQLite/Postgres configs initialize and dispose cleanly.

#### Checkpoint 2.2: Direct `account` CRUD commands via `build_server_services()`
- Implement `consortium/cli/operations/accounts.py` and `consortium/cli/commands/account.py`:
  - `list [--role <role>]`
  - `show <account> [--permissions]`
  - `create <username> [--role <role>] [--password <pw> | --password-stdin] [--interactive]`
  - `update <account> [--username <new>] [--role <new>] [--password <pw> | --password-stdin]`
  - `passwd <account> [--password <pw> | --password-stdin]`
  - `delete <account> [...]`
- Resolve `<account>` by username or UUID / unambiguous UUID prefix through `UserAccountsService`.
- Enforce password redaction everywhere, mutually exclusive password flags, masked TTY prompts when omitted interactively, last-admin confirmation guard, and stderr notice regarding live-server in-memory sessions on `delete` / role `update`.
- **Review gate**: Tests against a temporary file-backed SQLite database verify full CRUD lifecycle, custom role validation via `AuthorizationService`, password redaction in text and `--json`, `--password-stdin`, duplicate username / invalid role / missing account errors, last-admin guard, and non-TTY behavior.

#### Checkpoint 2.3: Interactive `account` browser and final help polish
- Implement `consortium/cli/ui/account_browser.py` using shared `ui/widgets.py` (search, role filter tabs, detail view with role permissions, create/edit/passwd/delete actions, fresh re-query on every step, redacted equivalent-command hints).
- Wire bare `consortium account` and `consortium account browse`.
- Finalize root and group `--help` examples across all five commands.
- **Review gate (Phase 2 Sign-off)**: Interactive browser tests pass; no DB sessions held across prompts; full test suite and pre-commit hooks pass.

---

## 6. Out of Scope / Follow-up Items

- **Docs site updates**: Removing `docs/scripts/manage-components.md` and `docs/scripts/manage-repository.md`, updating `docs/scripts/scripts-overview.md` and `zensical.toml`, and writing new CLI usage docs (including the `--password` exposure warning). Can be done in a dedicated follow-up docs commit right after Phase 1 and Phase 2 so the docs site never has dead references.
- **Packaging**: Adding `[build-system]` and `[project.scripts]` (`consortium = "consortium.cli.main:main"`) in `pyproject.toml`.
- **DB-backed session revocation**: Moving active operator sessions out of in-memory `UsersService` so offline CLI account deletions and role changes immediately revoke live server sessions.
- **Unchanged scripts**: `scripts/install.sh`, `scripts/install.ps1`, and `scripts/generate_distilled_mitre_attack_data.py` stay in `scripts/`.
