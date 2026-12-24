# install.ps1

`install.ps1` installs the prerequisites for a local Consortium install on Windows, using
[winget](https://learn.microsoft.com/windows/package-manager/winget/) as the package
manager. It checks what is already present, reports what is missing, asks for permission
before changing anything, installs the missing tools, clones Consortium into `.\Consortium`
(with permission) when run outside an existing checkout, and then offers to install
dependencies with `uv sync --all-packages` and create an initial administrator account.

Local installs use the shipped SQLite database (`data\server\consortium.db`) by default.
Pass `-WithPostgres` to also install PostgreSQL, create the `consortium` role and
database, and configure `data\server\server_config.yaml` to use PostgreSQL.

The script only ever adds tools. It does not upgrade, reconfigure, or remove anything that
is already installed.

## Running the script

### Remote one-liner (Recommended)

```powershell
irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
```

Pass flags by invoking the downloaded script as a scriptblock:

```powershell
& ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -Help
& ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -WithPostgres
& ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -Yes -SkipDocker -InstallDir C:\consortium
```

Or set environment overrides before piping into `iex`:

```powershell
$env:CONSORTIUM_WITH_POSTGRES = '1'
irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
```

When run outside a Consortium checkout, the script asks for permission before cloning into
`.\Consortium` (or `-InstallDir`). Running via `iex` returns cleanly to your PowerShell
prompt without closing the terminal window.

### From an existing checkout

Run it from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`-ExecutionPolicy Bypass` applies to that one invocation only and leaves the machine's
execution policy untouched. When run inside an existing Consortium checkout (or when the
current directory or `.\Consortium` already contains `consortium.py` and `pyproject.toml`),
the script uses that checkout directly without cloning.

Administrator rights are not needed to start the script. `winget` elevates on its own for
the packages that require it, which shows a UAC prompt during the install.

### Options

| Option               | Effect                                                                                                           |
|----------------------|------------------------------------------------------------------------------------------------------------------|
| `-Yes`               | Answer yes to every prompt, for an unattended run. Also passes `--disable-interactivity` to `winget`.            |
| `-CheckOnly`         | Report what is found and what is missing, then exit without installing or cloning anything.                      |
| `-WithPostgres`      | Also install PostgreSQL, create the `consortium` role/database, and configure `data\server\server_config.yaml` to use it. |
| `-SkipDocker`        | Skip checking and installing Docker Desktop (only needed for agent generators that compile payloads in containers). |
| `-SkipSync`          | Do not offer to run `uv sync --all-packages` once the prerequisites and repository are in place.                 |
| `-InstallDir <path>` | Directory to clone Consortium into when run outside a checkout (default: `.\Consortium`).                        |
| `-Help`, `-h`        | Print usage and all available flags, then exit.                                                                  |

`Get-Help scripts\install.ps1 -Full` also prints full help when invoked from a checkout.

### Environment overrides

| Variable                   | Equivalent option              |
|----------------------------|--------------------------------|
| `CONSORTIUM_YES=1`         | `-Yes`                         |
| `CONSORTIUM_CHECK_ONLY=1`  | `-CheckOnly`                   |
| `CONSORTIUM_WITH_POSTGRES=1` | `-WithPostgres`              |
| `CONSORTIUM_SKIP_DOCKER=1` | `-SkipDocker`                  |
| `CONSORTIUM_SKIP_SYNC=1`   | `-SkipSync`                    |
| `CONSORTIUM_INSTALL_DIR`   | `-InstallDir`                  |
| `CONSORTIUM_REPO_URL`      | Override the Git clone URL     |
| `CONSORTIUM_BRANCH`        | Clone a specific branch or tag |

Without `-Yes`, a run that is not interactive (a scheduled task, a pipeline) declines
every prompt rather than hanging. Declining the missing-prerequisites or repository-clone
prompt exits `1`; declining optional dependency sync, PostgreSQL setup, or account
creation does not cause failure.

## What it checks for

`winget` is checked first. It ships as part of the **App Installer** package, and when it
is missing the script explains where to get it and stops without touching anything else.

| Requirement    | Included when         | How it is detected                                                                    |
|----------------|-----------------------|---------------------------------------------------------------------------------------|
| Python 3.14+   | Always                | `py -3.14`, `py -3`, `python`, then `python3`, falling back to a `uv` managed interpreter |
| Git            | Always                | `git --version`                                                                       |
| uv             | Always                | `uv --version`                                                                        |
| PostgreSQL     | `-WithPostgres`       | `psql --version`, or `psql.exe` under `C:\Program Files\PostgreSQL\*\bin`             |
| PostgreSQL svc | `-WithPostgres`       | Running `postgresql*` Windows service, or `pg_isready` succeeding                     |
| Docker Desktop | Unless `-SkipDocker`  | `docker --version`, or the installed `Docker Desktop.exe`                             |
| Docker engine  | Unless `-SkipDocker`  | `docker info` succeeding, which only happens against a running engine                 |

Details on the Python check:

- A version older than 3.14 is reported as missing, and the version that was found is
  named in the report so it is clear why.
- `python.exe` and `python3.exe` under `WindowsApps` are app execution aliases. When the
  Microsoft Store Python is not installed they are stubs that open the Store rather than
  reporting a version, so the script treats them as absent unless the Store package is
  actually installed. Every other alias in that directory, `winget.exe` included, is used
  normally.
- `uv` can manage interpreters itself, and `uv run` and `uv sync` pick a managed
  interpreter up automatically, so an interpreter that only `uv` knows about satisfies the
  requirement. The report names it as `uv managed`.

## What it installs

Only the missing entries are acted on. The script prints the plan first, then asks a
single question before running any of it:

| Requirement    | winget package ID                                               |
|----------------|-----------------------------------------------------------------|
| Python 3.14+   | `Python.Python.3.14`                                            |
| Git            | `Git.Git`                                                       |
| uv             | `astral-sh.uv`                                                  |
| PostgreSQL     | `PostgreSQL.PostgreSQL.18` (with `-WithPostgres`)               |
| Docker Desktop | `Docker.DockerDesktop` (unless `-SkipDocker`)                   |

Each is installed with `winget install --id <id> --exact --source winget`, accepting the
package and source agreements. A package `winget` reports as already installed is treated
as a success rather than a failure.

If `-WithPostgres` is passed and the PostgreSQL service is not running, the script
attempts to start the installed `postgresql*` Windows service. Unless `-SkipDocker` is
passed, if the Docker engine is not running, the script starts Docker Desktop after the
installs rather than installing anything for it.

## After installing

Installers write to the machine and user PATH, which a process that is already running
does not see, so the script rebuilds its own PATH from the registry before re-checking.
This does not always cover every tool, so anything still reported as missing immediately
after being installed is usually present in a **new** terminal: open one and run the
script again before installing that tool by hand.

Once prerequisites are ready:

1. If run outside an existing checkout, the script asks for permission and clones
   Consortium into `.\Consortium` (or `-InstallDir`).
2. Unless `-SkipSync` is passed, the script offers to run `uv sync --all-packages` in the
   repository root to install the framework and bundled extension dependencies.
3. If `-WithPostgres` was passed and PostgreSQL is running, the script offers to create
   the `consortium` role (password `consortium`) and `consortium` database, and updates
   `server.database.url` in `data\server\server_config.yaml` to
   `postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium`.
4. With the environment synced and database ready (SQLite by default, or PostgreSQL when
   `-WithPostgres` succeeded), the script offers to create an administrator account
   `admin` with the `ADMIN` role and a generated password, and saves those credentials in
   `data\client\client_config.yaml` so `uv run consortium.py client` logs in without
   further setup. If the account already exists, nothing is changed.

## Exit codes

| Mode         | Code | Meaning                                                                                                                                      |
|--------------|------|----------------------------------------------------------------------------------------------------------------------------------------------|
| Normal       | `0`  | Required tools are present; repository is ready; sync succeeded, was declined, or was skipped. Optional database/account steps may be declined. |
| Normal       | `1`  | `winget` is missing, the missing-prerequisites or clone prompt was declined, a required tool remains missing, or an attempted clone/sync failed. |
| `-CheckOnly` | `0`  | All checked tools and services are present.                                                                                                  |
| `-CheckOnly` | `1`  | A checked tool or service is missing.                                                                                                        |

`-Help` exits `0`. During normal execution, an unavailable Docker engine or (with
`-WithPostgres`) an unavailable PostgreSQL service is reported as a warning rather than a
failure. In `-CheckOnly` mode, any missing checked service causes exit `1`.
