# Consortium CLI Implementation Plan

Status: Proposed for review. Implementation has not started.

Component and repository management will become part of Consortium, with one set of operations exposed through direct commands and interactive browsers. The design supports browsing and discovery while keeping every operation available for automation.

Component management is local filesystem work owned by `consortium.cli`: discovery, manifest inspection, enable/disable, installation, removal and scaffolding. Component manifests remain JSON files. Their `enabled` field tells the server whether to load a component; changing that field is a pre-start configuration operation, not a runtime server operation. Installation places source files on disk; loading imports and constructs components later through the existing server machinery.

Resource repository management uses the existing server services as its authoritative Python API. Only repository metadata for assets, artifacts and payloads is planned to move from JSON into SQL. The repository CLI does not implement persistence or depend on its storage format. That later migration changes repository service internals and composition while preserving CLI behavior. Implementing SQL storage is outside this plan.

**1. Command structure and entry points**

Keep four top-level commands:

```text
consortium server
consortium client
consortium component
consortium repo
```

`component` manages installed extensions. `repo` manages local assets, artifacts and payloads.

Plugins, event hooks, listeners and agents remain component categories. They will be visible in help, filters and creation prompts, rather than becoming separate top-level commands.

The existing launch commands and options remain supported. Move their parsing into `consortium.cli`, and make the root `consortium.py` a thin entry point. Add `consortium/__main__.py` so both source-checkout invocations work:

```powershell
uv run consortium.py component list
uv run python -m consortium component list
```

The examples below use `consortium` as shorthand. Creating an installable distribution and a shell-level `consortium` command is a separate packaging change, since the current project has no console-script configuration.

| Invocation | Result |
|---|---|
| `consortium` | Compact help |
| `consortium component` | Component browser |
| `consortium repo` | Repository browser |
| `consortium component browse` | Explicit component browser |
| `consortium repo browse assets` | Browser opened directly to assets |
| Complete operation | Execute directly |
| Missing required argument | Usage error explaining what is missing |
| Interactive operation without a terminal | Error directing the caller to direct commands |

Only explicit interactive operations collect missing information. An incomplete direct command will not unexpectedly open a wizard.

**2. Component types and identification**

Use these public type names consistently:

| CLI and manifest type | Installation directory |
|---|---|
| `plugin` | `consortium/components/plugins/` |
| `event-hook` | `consortium/components/event_hooks/` |
| `listener` | `consortium/components/listeners/` |
| `agent` | `consortium/components/agents/` |

An agent installation contains its associated template, type and generator. A listener installation contains its associated template, type and implementation. There will be no independent `generator` installation category in this change.

Identify installed components by their path relative to the components directory:

```text
plugins/example
listeners/vendor/example_http
event_hooks/audit
```

These identifiers work without importing component code. CLI component operations discover manifests and resolve identifiers against the local component directories. Invalid manifests remain identifiable by their directory so they can be inspected or removed. The identifiers refer to installed source locations; no database record or server registration is involved.

Short names will be accepted when they identify exactly one component. Ambiguous names produce a list of matching identifiers. Direct commands will never select an arbitrary match.

**3. Component commands**

Implement this command surface:

```text
consortium component list
consortium component list --type plugin --state enabled
consortium component show <component>
consortium component show <component> --load
consortium component enable <component> [...]
consortium component disable <component> [...]
consortium component create <type> <name>
consortium component create --interactive
consortium component install <source> [options]
consortium component install --interactive
consortium component uninstall <component> [...]
consortium component browse [--type <type>]
```

The behavior will be:

- `list`: show identifier, type, manifest enabled state and local validation problems.
- `show`: show manifest information, entry point, location and declared dependencies.
- `show --load`: additionally import the component to inspect class metadata.
- `enable` / `disable`: atomically update the selected local manifest's `enabled` field, preserving its other fields; already having the requested state is a successful no-op.
- `create`: generate a component scaffold.
- `install`: copy a component from a supported source into its destination.
- `uninstall`: remove the selected installed component directory.
- `browse`: open the interactive browser.

Normal listing and inspection will not import components or initialize server singletons. Invalid manifests remain visible and can be inspected or uninstalled.

Messages distinguish installation configuration from runtime state:

```text
Enabled plugins/example in its manifest.
```

The CLI will not report that a component is running based on its configured state. Enabling does not load or start a component; disabling does not unload or stop one. Installing does not register or instantiate it in a running server. These operations work before server startup.

**4. Manifest types and compatibility**

Add an optional `type` field to component manifests:

```json
{
  "type": "plugin",
  "entry_point": "plugin:Plugin",
  "enabled": true
}
```

The current loaders use schemas with `additionalProperties: false`. Therefore, this change includes:

- Matching support in the CLI manifest validator and all four existing loader schemas.
- Support for the optional `type` field.
- Validation that a declared type matches the loader handling the component.
- Consistent handling in server dependency discovery.
- New scaffolds that include `type`.

Existing manifests without `type` remain valid. CLI discovery and server loading use their containing component directory as the legacy type context.

Existing component files will not need a bulk migration. Existing entry-point syntax remains unchanged.

Installation resolves types as follows:

| Source manifest | Supplied `--type` | Result |
|---|---|---|
| Declares a type | Omitted | Use declared type |
| Omits type | Present | Use supplied type |
| Omits type | Omitted | Ask in interactive mode; error in direct mode |
| Declares same type | Present | Accept |
| Declares conflicting type | Present | Report mismatch |

The installer will not infer type by executing Python code.

The installed manifest file remains the source of component configuration. The CLI reads and writes it directly through shared local functions under `cli.operations`. The server reads the manifest when deciding whether and how to load the component. There is no separate installed component metadata store, SQL migration, catalog service or registration transaction in this design.

Keep one local manifest validator/writer for both CLI interfaces and the migrated scripts. Limited overlap with server manifest validation is intentional: field requirements, field types, type consistency and entry-point syntax must agree. Cover those contracts with compatibility fixtures. Reuse an existing lightweight helper if it is directly usable, but do not relocate loader code or introduce server services solely to avoid duplicating a small stable descriptor contract. Dependency checks, interface validation and executable loading remain in the existing loaders.

**5. Installation workflow**

Support the source forms the current script provides:

```text
consortium component install ./example --type plugin
consortium component install <git-url> --source-kind git
consortium component install <archive-url> --source-kind archive
```

Existing local directories are recognized directly. Unambiguous remote forms can be recognized automatically; `--source-kind` resolves ambiguous URLs.

| Option | Purpose |
|---|---|
| `--type` | Supply the type for an untyped component |
| `--select <relative-path>` | Select a component within a source; repeatable |
| `--all` | Select every discovered component |
| `--name <name>` | Override the destination folder for a single component |
| `--ref <ref>` | Select a Git branch, tag or commit |
| `--allow-invalid` | Explicitly permit installation with manifest validation errors |
| `--dry-run` | Show the proposed installation |
| `--interactive` | Use the installation wizard |

The workflow is:

1. Resolve the source or fetch it into temporary staging.
2. Discover and inspect manifests in the staged source using the CLI's local component operations.
3. Select the component or components.
4. Resolve each component's type.
5. Validate destination names and check for collisions.
6. Present the installation plan when interactive or using `--dry-run`.
7. Recheck destinations and place each complete staged component directory into its final location through the CLI's local installation helper.
8. Report installed components and failures; clean up temporary downloads.

Multiple discovered components require `--select` or `--all` in direct mode. Interactive mode provides a selection list.

For a mixed source, declared manifest types determine each destination. A supplied `--type` must agree with declared types; it cannot silently reclassify them.

Destination names must be valid within the existing import layout and remain inside the selected component directory. Existing destinations are rejected; there will be no implicit merge or overwrite.

Installation will preserve the existing exclusion of VCS and cache files. Archive extraction will validate paths and link targets before writing.

`--allow-invalid` preserves the current script's deliberate ability to install an invalid component. It does not bypass destination checks, resolve a missing type, or override an explicit type conflict.

A dry run may fetch a remote source to inspect it, but will not install anything. Batch installation preflights all selections before writing and the CLI rechecks relevant filesystem state immediately before placing each component. Stage the complete directory on the destination filesystem, outside loader discovery, and use a final move that refuses an existing destination. Report failures and any required cleanup without claiming batch-wide atomicity. A later failure does not silently remove earlier successful installations.

The manifest travels with the component's source files. Completing the filesystem installation is the entire install operation; it does not call server component registration, load hooks or a database. Uninstall similarly removes the local component directory and reports partial filesystem failures without pretending to unload an existing runtime instance.

**6. Component creation and dependencies**

Move the four existing scaffolds into packaged template resources used by the CLI operations.

Direct creation will use documented defaults and optional arguments for:

```text
--label
--description
--version
--compatible-framework-version
--author
--dependency
```

Type-specific options include plugin autostart and event-hook subscriptions.

For example:

```text
consortium component create plugin example
consortium component create event-hook audit --interactive
```

The wizard asks for missing values, displays the destination and generated files, and then creates the component.

Creation will:

- Include the new manifest type using the CLI's local manifest writer.
- Validate generated names and identifiers.
- Escape supplied values correctly when generating Python and project configuration; serialize the manifest through the shared local JSON writer.
- Refuse an existing destination.
- Avoid leaving a discoverable, half-written scaffold on failure.

The CLI renders source templates and the manifest in staging, then uses the same local directory-placement helper as installation. Creation does not require a running server or instantiate server component services.

Requested Python dependencies will be added through `uv add`, following the project rule. The implementation will not generate dependency lists by hand.

Installing an existing component copies its dependency declarations. Installation itself does not automatically synchronize the project environment; the existing server dependency workflow remains responsible for that.

**7. Repository commands**

Implement:

```text
consortium repo list
consortium repo list <repository> [--status <status>]
consortium repo show <repository> <id>
consortium repo open <repository> <id>
consortium repo export <repository> <id> --to <directory>
consortium repo delete <repository> <id> [...]
consortium repo clear <repository>
consortium repo clear <repository> --include-untracked
consortium repo browse [<repository>]
```

Repository names are `assets`, `artifacts` and `payloads`.

`repo list` summarizes the repositories. Listing one repository shows resource IDs, names, file/directory kind, size and status.

Statuses distinguish:

- Tracked resources present on disk.
- Tracked resources missing from disk.
- Untracked filesystem entries.

Full resource IDs and unambiguous prefixes are accepted. Resource names remain display metadata because they need not be unique.

Untracked resources use an explicit selector:

```text
consortium repo show assets --untracked <relative-path>
consortium repo export assets --untracked <relative-path> --to ./exports
consortium repo delete assets --untracked <relative-path>
```

These paths are resolved within the selected repository.

`export` preserves the resource's display name where usable. Existing destination files require explicit replacement through `--overwrite`; `--yes` alone does not authorize overwriting.

`open` opens an exported temporary copy, preserving the current script's behavior.

Cleanup semantics are exact:

- `clear`: remove tracked resources and their metadata records.
- `clear --include-untracked`: also remove untracked contents, leaving no resource records or resource content in the selected repository.
- The current file implementation preserves or restores `.gitkeep` and the empty metadata index. Those are service implementation details, not CLI contracts or user-selectable reset targets.
- Failed deletions retain the metadata needed to identify what remains.

Expose public query operations on `RepositoryService` for inspection of current persisted state, including missing and untracked resources. Queries do not create metadata files, drop missing records or save repairs. The CLI calls a query for every listing, refresh and detail view; it never performs a load-once/save-later sequence or depends on the service's private in-memory index.

The JSON implementation factors parsing, validation and resource construction internally within the existing server service. Existing server startup reconciliation remains supported. Whether an internal non-reconciling load helper is needed is a service implementation decision, not an API the CLI must orchestrate. After migration, those same public query operations read the database at each operation.

Maintenance commands use public service methods that acquire the necessary access, read current records, resolve targets and apply changes. The CLI passes identifiers and intent, not modified records or a replacement metadata index. Add public inspection or maintenance methods where needed, including untracked inventory and full cleanup. Keep repository storage behavior under `consortium.server`; there is no second JSON reader, writer or deletion implementation in the CLI.

Corrupt JSON metadata is displayed as a service error, not silently treated as an empty index. Operations needing that index fail clearly. Explicit full cleanup can use a service-owned filesystem inventory in the current implementation. A future database connection or query failure must likewise fail clearly rather than falling back to filesystem discovery and treating the result as authoritative metadata.

**8. Interactive browsers**

Use `prompt_toolkit` for interaction and Rich for formatted output, retaining the existing dependencies.

The component browser starts with all components and offers category filters:

```text
All   Plugins   Event hooks   Listeners   Agents
```

The repository browser starts with an overview of assets, artifacts and payloads. Selecting one opens its resources.

Both browsers provide:

- Search and relevant filters.
- Keyboard navigation.
- Detail views.
- Multiple selection for supported batch actions.
- An action menu.
- Refresh.
- Preserved selection, search and scroll position after actions.
- A visible breadcrumb and compact key hints.

Browsers retain presentation state such as filters, selected identifiers and scroll position. The component browser rereads local manifests on refresh, opening details and after an action. The repository browser queries repository services at those points. Displayed rows are snapshots, not editable persistent objects. Component mutations revalidate current filesystem state; repository mutations ask services to resolve current records. A target removed by another caller produces a clear result.

Bulk operations use explicit selected identifiers. If a repository clear operation resolves to a different target set after confirmation, return a conflict requiring a fresh preview rather than silently expanding the confirmed selection. Future repository database sessions and transactions stay scoped to service operations, never across interactive prompts. Component browsing has no database session.

Use a consistent keyboard scheme:

```text
Up/Down     Move
Enter       Details
Space       Select
/           Search
a           Actions
r           Refresh
Esc         Back
Ctrl+C      Cancel / exit
```

Space selects items; it does not immediately toggle enablement.

Creation and installation use guided forms. Browsing uses persistent lists rather than repeatedly restarting a sequence of questions.

Destructive actions show the exact selected targets and default to cancellation. After an operation, display a compact result and return to the same browsing context.

The action result can show an equivalent direct command so users can reproduce the operation in automation.

**9. Local maintenance and server coordination**

These commands operate on the local Consortium installation.

Resolve paths relative to that installation, independently of the current working directory. Relative source and export paths remain relative to the caller's current directory.

The current repository JSON implementation requires coordination because the running server holds an in-memory resource index. This is a repository persistence requirement, not a restriction on local component manifest operations or a permanent requirement that repository service calls must be offline.

Implement an OS-backed repository maintenance lock:

- The server holds the relevant repository locks before loading metadata and until shutdown completes.
- The server-owned local maintenance entry points acquire the same locks before reading current metadata and mutating it. CLI callers do not orchestrate lock files or load/save ordering.
- A busy repository produces a clear error.
- Startup failure and process exit release locks.
- A leftover lock file alone does not mean the repository is busy.

This belongs at server lifecycle and server-owned maintenance boundaries. Generic repository primitives do not acquire a new mandatory process lock. On a later SQL migration, the service can replace JSON exclusivity with database transactions and appropriate concurrency checks. Filesystem content changes still need coordination; a database transaction alone cannot roll back copied or deleted files. These choices remain behind the service API.

Read-only inspection can remain available while the server runs, but represents a changing filesystem view rather than a guaranteed snapshot. Export and open detect and report concurrent changes where possible.

Component commands directly edit manifest files or install/remove source directories before loading. They do not acquire repository locks or require a live server. Any existing server reload behavior remains responsible for observing file changes; the CLI does not load, unload, start or stop runtime instances as part of enable/disable or install/uninstall. The repository SQL migration has no effect on component manifests or component lifecycle semantics.

Remote resource management continues through the existing API/client, preserving its RBAC and event behavior.

**10. Automation, output and failure behavior**

Support these common options where applicable:

| Option | Behavior |
|---|---|
| `--json` | Structured result on stdout |
| `--yes` | Answer confirmation prompts |
| `--dry-run` | Inspect and report a proposed mutation |
| `--verbose` | Additional operational details |

`--yes` will not select unspecified targets, allow invalid components, or overwrite existing files.

Direct destructive commands prompt in a terminal unless `--yes` is supplied. Without a terminal, a required confirmation produces an error.

JSON output uses a consistent envelope:

```json
{
  "ok": true,
  "result": {},
  "errors": []
}
```

Batch results identify successes and failures separately. Diagnostics and progress go to stderr; stdout remains parseable.

Exit codes:

```text
0    Success, including an idempotent no-op
1    Operation failure or partial failure
2    Invalid arguments, unresolved selection or missing confirmation
130  User cancellation
```

Help shows common examples first. Normal success output is a short summary rather than a banner or a dump of internal paths.

**11. Internal organization**

Use this structure:

```text
consortium/
    __main__.py
    cli/
        __init__.py
        main.py
        context.py
        commands/
            server.py
            client.py
            component.py
            repo.py
        interactive/
            components.py
            repositories.py
            widgets.py
        output.py
        operations/
            __init__.py
            components.py
            manifests.py
            repositories.py
            installation.py
            scaffolding.py
        templates/
```

There is no new top-level `consortium.management` package. Direct commands and interactive browsers share workflow functions under `consortium.cli.operations`. Keep small result types and exceptions beside their operations until multiple modules need to share them.

Local component operations, manifest reading/writing, installation and scaffolding belong under `consortium.cli`. There is no new component catalog service, database or server metadata API. Existing component loaders and registries retain their loading and runtime responsibilities. Server changes for components are limited to consuming the optional manifest type consistently and narrowly fixing import coupling needed for explicit executable inspection.

Repository services, models, objects and persistence remain under `consortium.server`. Their public operations are the repository CLI's storage boundary and the place where future SQL support will be implemented.

Responsibilities:

- `cli.commands` and `cli.interactive`: arguments, prompts, presentation, confirmations and exit codes.
- `cli.operations.components` and `cli.operations.manifests`: local component discovery, identifier resolution, inspection, manifest validation/serialization and enabled-state updates/removal.
- `cli.operations.installation` and `cli.operations.scaffolding`: source acquisition, selection, destination checks, template rendering, staging and placement of component directories.
- `cli.operations.repositories`: compose repository service queries and maintenance operations without duplicating persistence.
- `cli.context`: provide local paths and lazily compose repository services, supplying configuration and managing their lifecycle; compose existing loaders only for explicit executable inspection.
- Existing server component loaders and registries: consume manifests, validate executable components, import/construct them and manage runtime registration/lifecycle.
- Existing server repository services, models and objects: authoritative resource queries, identifier resolution, validation, persistence and coordinated maintenance.

Both CLI interfaces call the same operation functions. Operations return structured results and raise typed exceptions. They do not print, prompt, or terminate the process.

Reuse `PathsService` for the existing local paths without running server preflight. Compose `RepositoryService` through a small server-owned construction helper shared with server startup, supplying the same repository-specific persistent data model. This gives a future repository SQL connection/session dependency one construction path to change. Do not import `server_singletons` or start FastAPI to obtain paths or services. Local repository instances share implementation and configured persistence with the server, not its process memory. Ordinary component operations require only local paths and filesystem helpers.

Repository service queries return detached result values suitable for rendering, rather than mutable storage entities, ORM sessions or handles into a private index. The CLI can retain display results but cannot use them as authoritative state for later repository writes. Repository service operations own transaction and error boundaries. Follow existing synchronous/asynchronous service conventions; do not add a speculative database abstraction or force a new execution model solely for the future repository SQL migration.

Higher-level services such as `AssetsService`, `ArtifactsService` and `PayloadsService` have event and runtime dependencies. Compose them only when a workflow actually requires their domain behavior, with real dependencies and lifecycle handling. The initial offline repository maintenance commands operate through `RepositoryService`; live domain operations continue through the API. Do not introduce fake events, user or agent services to satisfy constructors.

For component discovery and configured-state changes, use the shared CLI filesystem operations without loading executable component classes. Explicit class inspection may compose existing loader services when needed; fix import coupling narrowly rather than bootstrapping server singletons. Do not expose install or enabled-state mutation as server service operations just for the CLI.

Keep `argparse`. Use explicit command registration and lazy imports; this change does not need a command-plugin framework.

**12. Migration sequence and verification**

Implement the following ten commits in order. Each commit includes its supporting code, relevant tests and built-in help changes, and leaves existing entry points usable. A commit may depend on earlier commits, but must not require an unfinished later commit to work. Only advertise commands and flags once they are implemented. These are planned commit boundaries, not authorization to implement or create commits yet.

**Commit 1: Add optional component manifest types compatibly**

Suggested subject: `feat(components): support optional manifest types`

- Add the optional `type` field to the four existing loader schemas and the current component script's local manifest validation. Update server dependency discovery only where needed to handle it consistently.
- Check declared type against the component directory/loader context while preserving untyped manifests and existing domain-specific exceptions.
- Update the current script's new-component scaffolds to emit the type so the format is usable immediately. Existing component files need no bulk migration.
- Keep discovery, enable/disable and installation in the existing script at this step. No catalog service or new server mutation API is introduced.
- Add compatibility fixtures for legacy and typed manifests, conflicting/unknown types and entry-point syntax. The fixtures cover the common descriptor contract; they do not require CLI static inspection to perform executable validation.

Completion boundary: the existing script and server accept the new optional field together, with legacy components still supported. The change establishes format compatibility only; it does not relocate local component management into server services.

**Commit 2: Expose current repository state without reconciliation**

Suggested subject: `feat(server): add read-only repository inspection operations`

- Add public repository queries returning detached resource and status results, including missing records and untracked entries.
- Reuse parsing, validation and resource construction internally within `RepositoryService`; preserve existing server startup reconciliation.
- Query persisted state on each inspection. Avoid initializing files or modifying metadata during queries.
- Route the current repository script's browsing and metadata inspection through these methods. Remove its duplicate metadata parsing and checksum implementation where the service/object APIs provide the behavior.
- Verify no disk writes during inspection, retained missing records, corrupt metadata errors, accurate untracked classification and visibility of changes between queries.

Completion boundary: repository browsing works through the service while retaining the old script UI. There is no public CLI load/save protocol to replace when metadata moves into SQL.

**Commit 3: Make local repository maintenance service-owned**

Suggested subject: `feat(server): coordinate local repository maintenance operations`

- Add the public maintenance operations needed for tracked/untracked deletion, export and clear. Reuse existing resource mutation and persistence mechanisms inside the service.
- Resolve targets from current state under the required coordination. Preserve missing records until explicitly removed, and do not reconcile unrelated records as a side effect of a targeted mutation.
- Add server lifecycle ownership and local maintenance acquisition of the current JSON repository locks, including cleanup on startup failure and shutdown.
- Keep preview results detached. Revalidate before execution; a changed target set cannot silently broaden a confirmed bulk operation.
- Adapt the existing repository script's mutations and export to these entry points so it participates in the same coordination immediately. Remove its direct index writes and duplicate tracked-resource deletion logic.
- Verify exclusion between processes, lock release, targeted deletion, partial failures, unchanged metadata for failed filesystem deletions, stale previews and export collisions. Preserve existing documented limits when bytes have been deleted but a metadata save fails.

Completion boundary: both existing server code and the legacy repository tool use service-owned storage behavior. JSON locking can later be replaced inside the server implementation without altering caller workflows.

**Commit 4: Establish the CLI package and local composition**

Suggested subject: `refactor(cli): introduce package entry points and service composition`

- Move existing server/client parsing into `consortium.cli` with lazy command imports.
- Add `consortium.__main__` and retain `consortium.py` as a forwarding entry point.
- Reuse existing path resolution and add a small server-owned construction helper for repository services, used from server startup and `cli.context`. There is no component metadata service to construct.
- Have `cli.context` manage operation resources without importing `server_singletons`, starting FastAPI or running unrelated startup procedures. Future repository database sessions belong behind this boundary. Local component operations use paths without constructing repositories or runtime component services.
- Establish shared CLI output, typed error translation, exit codes and confirmation handling for subsequent commands.
- Verify existing launch argument compatibility, both entry points, lazy construction and cleanup, and absence of runtime service initialization when requesting help.

Completion boundary: the packaged CLI launches the existing server/client correctly. Management commands are introduced in subsequent commits without exposing incomplete placeholders.

**Commit 5: Add direct component inspection and configuration commands**

Suggested subject: `feat(cli): add component inspection and configuration commands`

- Add `component list`, `show`, `show --load`, `enable`, `disable` and `uninstall` with their documented filters and batch behavior.
- Move local discovery, identifier resolution, manifest inspection and enable/disable into `cli.operations.components` and `cli.operations.manifests`. Both CLI interfaces will use these functions; they read/write component manifests directly.
- Implement atomic enabled-state updates that preserve other fields and local component-directory removal with clear partial-failure results. These operations do not register, load, start, unload or stop components.
- Adapt the corresponding operations in the current component script to call these local functions, removing duplicated code between the two CLI entry points while retaining the limited manifest-contract overlap with the loaders.
- Compose existing loaders only for explicit executable inspection, fixing any necessary import coupling without bootstrapping singletons.
- Provide direct-command JSON output, confirmations, dry-run behavior for mutations and useful ambiguity/error messages.
- Verify idempotence, invalid-component visibility/removal, field preservation, no implicit imports, current filesystem rechecks, partial removal failures and noninteractive behavior. Reuse commit 1's descriptor compatibility fixtures. Ordinary component commands must work without runtime services or repository/database initialization.

Completion boundary: users can inspect and configure components with direct commands. Until the browser exists, the bare `component` group shows command help.

**Commit 6: Add local component scaffolding**

Suggested subject: `feat(cli): add local component scaffolding`

- Move the four scaffold templates into `cli.templates` and implement rendering under `cli.operations.scaffolding`.
- Add a reusable local directory-placement helper under `cli.operations.installation`. It checks destinations, stages complete directories outside loader discovery on the target filesystem and refuses overwriting during final placement.
- Serialize manifests through the local helper introduced in commit 5. No server publication, metadata registration or database operation is involved.
- Add direct `component create` and its interactive wizard, including metadata and type-specific arguments, dependency handling through `uv add`, and dry-run previews.
- Route the old script's creation entry point through the shared workflow/wizard and remove its embedded templates and duplicate creation logic.
- Verify the four generated structures in temporary directories, escaping, typed manifests, existing-destination rejection, dependency invocation and cleanup on filesystem placement failure. Mock dependency installation in automated tests.

Completion boundary: creation works from the new CLI and old script through one local implementation. Its directory-placement helper is ready for source installation, and creation works before server startup.

**Commit 7: Add installation from local and remote sources**

Suggested subject: `feat(cli): add component source installation workflows`

- Implement source acquisition and staging under `cli.operations.installation`, including local directories, Git refs and HTTP archives.
- Add `component install` and its interactive wizard, selection options, explicit type fallback, destination naming, invalid-descriptor opt-in and dry-run behavior.
- Use the local manifest/discovery functions from commit 5 and directory-placement helper from commit 6 to inspect and install selected source components.
- Keep the entire installation operation in the CLI: source acquisition, type resolution, destination checks and file placement. Installation copies the manifest with the source; it does not invoke server registration or loading.
- Route the old script's installation flow through the new implementation and remove its duplicate installer.
- Verify source/type resolution, mixed selections, traversal/link handling, collisions, stale preflight results, batch partial failures and temporary staging cleanup. Use local fixtures and mocked remote acquisition for automated tests.

Completion boundary: the documented installation workflows work through one local CLI implementation, independent of a running server and without network access required for the test suite.

**Commit 8: Add direct repository commands**

Suggested subject: `feat(cli): add repository inspection and maintenance commands`

- Add `repo list`, `show`, `open`, `export`, `delete` and both clear modes, including untracked selectors and ID-prefix resolution through service operations.
- Implement shared workflow functions under `cli.operations.repositories`, composing the query and maintenance APIs from commits 2 and 3.
- Supply current repository-specific models through the server construction helpers; keep JSON filenames, lock paths and private indexes out of CLI operations.
- Implement concise text/JSON output, preview/confirmation handling and nonzero partial-failure results.
- Verify command behavior against temporary repositories and a fake public service whose records change between calls. The fake has no JSON files, private index or load/save methods, demonstrating that CLI workflows depend on the service contract.

Completion boundary: all direct repository operations work against server services. Until the browser exists, the bare `repo` group shows command help.

**Commit 9: Add the component browser and finish its script migration**

Suggested subject: `feat(cli): add component browser and migrate legacy entry point`

- Add shared interactive widgets and the component browser with search, filters, details, selection and actions.
- Use the same local operations as direct commands; rescan/reinspect component files when opening details, refreshing and after mutations.
- Preserve only presentation state across interactions. Revalidate selected identifiers against current filesystem state at execution. The browser does not hold runtime component instances or initialize repository/database services for ordinary browsing.
- Connect creation/installation wizards from commits 6 and 7. Implement documented bare-group and non-terminal behavior, cancellation and command equivalents.
- Replace `scripts/manage_components.py` with a thin wrapper launching the new component browser; remove remaining duplicated menus and operation code.
- Verify action/command equivalence, state preservation, externally changed manifests or removed directories between interactions, cancellation and compatibility-wrapper dispatch. Verify enable/install actions do not call runtime load/register operations.

Completion boundary: the component CLI and legacy script expose the complete new component interface through one implementation.

**Commit 10: Add the repository browser and finish its script migration**

Suggested subject: `feat(cli): add repository browser and migrate legacy entry point`

- Add repository overview, resource browsing, filters, details, selection and actions using the established widgets and repository operations.
- Display missing/untracked resources and service errors without interpreting storage files in the UI.
- Refresh current service state after actions, retain browsing context and handle stale selections/changed clear previews explicitly.
- Implement documented bare-group and non-terminal behavior, then replace `scripts/manage_repository.py` with a thin forwarding wrapper.
- Complete built-in root/group help with the final command surface and examples.
- Verify action/command equivalence, refresh visibility, no long-lived service transaction across prompts, compatibility-wrapper dispatch and complete entry-point integration. Include a fake service with no filesystem metadata to check that the browser has no storage-format dependency.

Completion boundary: both domains have direct and interactive interfaces, and both legacy scripts are compatibility wrappers. Component management uses local CLI filesystem operations; repository management uses server services as its only resource-metadata API.

**Verification and scope across all commits**

Relevant tests accompany the behavior in each commit. Test execution and linting require explicit authorization under the project rules; a planned verification item is not a claim that it has been run. Use temporary component trees and repositories rather than existing component contents or real repository data. Network acquisition and dependency installation in tests use controlled substitutes unless an explicit integration run is authorized.

Verify component behavior separately: manifests remain files, local inspection does not import component code, configuration changes preserve unrelated fields, installation and removal operate on local directories, and none of those operations performs runtime registration or lifecycle actions. Use descriptor compatibility fixtures to keep the deliberately small CLI/loader validation overlap aligned.

Verify repository storage independence through observable behavior: no repository JSON reads/writes or SQL queries in CLI workflows; each repository refresh queries the service; repository actions resolve current targets; no caller saves a previously loaded resource index; no browser holds a database session or mutable storage object across prompts. Component manifest JSON access is expected and is not prohibited by this repository boundary. Keep startup compatibility tests alongside repository service and construction changes.

Repository services continue using JSON in this implementation. A later SQL migration changes only repository metadata persistence, transaction/concurrency handling and composition. It preserves repository identifiers, query/mutation semantics and error behavior, while coordinating remaining resource filesystem operations and runtime notifications as required. Component manifests remain JSON files, and their CLI installation/configuration workflow is unaffected. Database schema design, data migration and a storage adapter framework are not deliverables of this CLI change.

Documentation-directory edits are outside this change; built-in help and command examples are included. The plan itself remains the reviewable specification until implementation is authorized.
