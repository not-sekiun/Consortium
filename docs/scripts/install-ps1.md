# install.ps1

`install.ps1` installs the prerequisites for a
[manual install](../getting-started/installation.md#manual-install) of Consortium on
Windows, using [winget](https://learn.microsoft.com/windows/package-manager/winget/) as
the package manager. It checks what is already present, reports what is missing, asks for
permission before changing anything, installs the missing tools, and then offers to set up
a local PostgreSQL database (`consortium`), install dependencies with
`uv sync --all-packages`, and create an initial administrator account.

The script only ever adds tools. It does not upgrade, reconfigure, or remove anything that
is already installed.

## Running the script

Run it from the repository root:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install.ps1
```

`-ExecutionPolicy Bypass` applies to that one invocation only and leaves the machine's
execution policy untouched. It is needed because the default policy on Windows blocks
unsigned scripts.

Administrator rights are not needed to start the script. winget elevates on its own for
the packages that require it, which shows a UAC prompt during the install.

### Options

| Option       | Effect                                                                                     |
|--------------|--------------------------------------------------------------------------------------------|
| `-CheckOnly` | Report what is found and what is missing, then exit without installing anything.           |
| `-Yes`       | Answer yes to every prompt, for an unattended run. Also passes `--disable-interactivity` to winget. |
| `-SkipSync`  | Do not offer to run `uv sync --all-packages` once the prerequisites are in place.          |

`Get-Help scripts\install.ps1 -Full` prints the same information from the script itself.

Without `-Yes`, a run that is not interactive (a scheduled task, a pipeline) declines
every prompt rather than hanging on one. Declining the missing-prerequisites prompt exits
`1`; declining optional database setup, dependency sync, or account creation does not
cause failure.

## What it checks for

winget is checked first. It ships as part of the **App Installer** package, and when it is
missing the script explains where to get it and stops without touching anything else.

| Requirement    | How it is detected                                                                   |
|----------------|---------------------------------------------------------------------------------------|
| Python 3.14+   | `py -3.14`, `py -3`, `python`, then `python3`, falling back to a uv managed interpreter |
| Git            | `git --version`                                                                       |
| uv             | `uv --version`                                                                        |
| PostgreSQL     | `psql --version`, or `psql.exe` under `C:\Program Files\PostgreSQL\*\bin`            |
| PostgreSQL svc | Running `postgresql*` Windows service, or `pg_isready` succeeding                    |
| Docker Desktop | `docker --version`, or the installed `Docker Desktop.exe`                             |
| Docker engine  | `docker info` succeeding, which only happens against a running engine                 |

Two details are worth knowing about the Python check:

- A version older than 3.14 is reported as missing, and the version that was found is
  named in the report so it is clear why.
- `python.exe` and `python3.exe` under `WindowsApps` are app execution aliases. When the
  Microsoft Store Python is not installed they are stubs that open the Store rather than
  reporting a version, so the script treats them as absent unless the Store package is
  actually installed. Every other alias in that directory, `winget.exe` included, is used
  normally.
- uv can manage interpreters itself, and `uv run` and `uv sync` pick a managed interpreter
  up automatically, so an interpreter that only uv knows about satisfies the requirement.
  The report names it as `uv managed`.

The Docker engine is listed as a requirement of its own because Docker Desktop being
installed does not mean the engine is running, and an agent generator that compiles its
payload in a container needs it running.

## What it installs

Only the missing entries are acted on. The script prints the plan first, then asks a
single question before running any of it:

| Requirement    | winget package ID          |
|----------------|----------------------------|
| Python 3.14+   | `Python.Python.3.14`       |
| Git            | `Git.Git`                  |
| uv             | `astral-sh.uv`             |
| PostgreSQL     | `PostgreSQL.PostgreSQL.18` |
| Docker Desktop | `Docker.DockerDesktop`     |

Each is installed with `winget install --id <id> --exact --source winget`, accepting the
package and source agreements. A package winget reports as already installed is treated as
a success rather than a failure, since the end state is the one that was asked for.

If the PostgreSQL service is not running, the script attempts to start the installed
`postgresql*` Windows service. If the Docker engine is not running, the script starts
Docker Desktop after the installs rather than installing anything for it. The engine
takes a moment to come up after that, so it may still be reported as not running at the
end of the same run.

## After installing

Installers write to the machine and user PATH, which a process that is already running
does not see, so the script rebuilds its own PATH from the registry before re-checking.
This does not always cover every tool, so anything still reported as missing immediately
after being installed is usually present in a **new** terminal: open one and run the
script again before installing that tool by hand.

When PostgreSQL is running, the script offers to create a `consortium` role (password
`consortium`) and `consortium` database if they do not already exist. The shipped
`data/server/server_config.json` uses a persistent SQLite database at
`data/server/consortium.db` by default; to use this PostgreSQL database instead, set
`database` in `data/server/server_config.json` (or `CONSORTIUM_DATABASE_URL`) to
`postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium`.

The script then offers to run `uv sync --all-packages` in the repository root, which
installs the framework dependencies along with the dependencies of every bundled
extension. Declining leaves you to run it yourself before starting the server. See
[Installing Extension Dependencies](../getting-started/installation.md#installing-extension-dependencies).

When the PostgreSQL setup step succeeds, the script also offers to create an administrator
account: an account `admin` with the `ADMIN` role and a generated password, written to the
database that `data/server/server_config.json` (or `CONSORTIUM_DATABASE_URL`) names—by
default the shipped SQLite file at `data/server/consortium.db`. It saves the username and
password in `data\client\client_config.json`, so `uv run consortium.py client` logs in
without further setup. If the account already exists, nothing is changed. Without this
step, create an account yourself (see [Creating the first
account](../server-usage/user-accounts.md#creating-the-first-account)).

When PostgreSQL is not running, the script skips PostgreSQL provisioning and the
account-creation prompt. With the shipped SQLite configuration, the server still runs
persistently without PostgreSQL (you just need to create the first account yourself). If
you configure the server to use PostgreSQL (or another database) and that database is not
reachable on startup—or if `database` is unset—the server falls back to an ephemeral
in-memory SQLite database holding `admin` with password `admin` (see
[Database](../server-usage/server-configuration.md#database)).

## Exit codes

| Mode | Code | Meaning |
|------|------|---------|
| Normal | `0` | Required tools are present; sync succeeded, was declined, or was skipped. Optional database and account setup may be declined. |
| Normal | `1` | winget is missing, the missing-prerequisites prompt was declined, a required tool remains missing, or an attempted sync failed. |
| `-CheckOnly` | `0` | All required tools and services are present. |
| `-CheckOnly` | `1` | A required tool or service is missing. |

During normal execution, a PostgreSQL service or Docker engine that remains unavailable
after the prerequisite steps is a warning rather than a failure. Database setup failures
and account creation failures are reported but do not change the exit status. Without
PostgreSQL reachable, the server still runs persistently against the shipped SQLite
database (falling back to an in-memory SQLite database only if `database` is unset or the
configured database cannot be reached); without Docker, everything except containerized
agent generators still runs. In `-CheckOnly` mode, either unavailable service causes exit
`1`.
