# install.sh

`install.sh` installs the prerequisites for a
[manual install](../getting-started/installation.md#manual-install) of Consortium on
Debian based Linux and on macOS. It checks what is already present, reports what is
missing, prints the exact commands it intends to run, asks for permission, installs the
missing pieces with the platform's package manager, and then offers to set up a local
PostgreSQL database (`consortium`), install dependencies with `uv sync --all-packages`,
and create an initial administrator account.

The script only ever adds tools. It does not upgrade, reconfigure, or remove anything that
is already installed.

| Platform             | Package manager                                                       |
|----------------------|------------------------------------------------------------------------|
| Debian based Linux   | `apt`, with `sudo` for the steps that need root                       |
| macOS                | Homebrew, installed first when it is not already present              |

Only `apt` is supported on Linux. On any other distribution the script stops and says so
rather than guessing at a package manager, leaving you to install the prerequisites
with the one your distribution uses. Any other operating system stops the same way, and
Windows is pointed at [`install.ps1`](install-ps1.md).

## Running the script

Run it from the repository root, as your normal user:

```shell
bash scripts/install.sh
```

Do not run it with `sudo`. On Linux it calls `sudo` itself for the `apt` steps and asks
for a password when one is needed, which keeps the tools that install per user (uv, and
any interpreter uv manages) belonging to your account. On macOS Homebrew refuses to run as
root altogether.

### Options

| Option              | Effect                                                                            |
|---------------------|------------------------------------------------------------------------------------|
| `-c`, `--check-only`| Report what is found and what is missing, then exit without installing anything.   |
| `-y`, `--yes`       | Answer yes to every prompt, for an unattended run. Also installs Homebrew in its `NONINTERACTIVE` mode. |
| `--skip-sync`       | Do not offer to run `uv sync --all-packages` once the prerequisites are in place.  |
| `-h`, `--help`      | Print usage and exit.                                                             |

Without `--yes`, a run whose input is not a terminal (a pipeline, a provisioning step)
declines every prompt rather than hanging on one. Declining the missing-prerequisites
prompt exits `1`; declining optional database setup, dependency sync, or account creation
does not cause failure.

## What it checks for

| Requirement    | How it is detected                                                                     |
|----------------|-----------------------------------------------------------------------------------------|
| Homebrew       | `brew` on PATH, or an install under `/opt/homebrew` or `/usr/local` (macOS only)        |
| Git            | `git --version`                                                                         |
| Python 3.14+   | `python3.14`, `python3`, then `python`, falling back to a uv managed interpreter         |
| uv             | `uv --version`                                                                          |
| PostgreSQL     | `psql --version` (also checking Homebrew's keg-only `postgresql@*` prefixes on macOS)   |
| PostgreSQL svc | `pg_isready` succeeding against a running PostgreSQL service                            |
| Docker         | `docker --version`                                                                      |
| Docker engine  | `docker info` succeeding, which only happens against a running engine                   |

Homebrew does not add itself to the PATH of a shell that is already running, so the script
looks for it under both of its usual prefixes (Apple silicon first, then Intel) and loads
its environment with `brew shellenv` when it finds one there.

A Python older than 3.14 is reported as missing, with the version that was found named in
the report so it is clear why. uv can manage interpreters itself, and `uv run` and
`uv sync` pick a managed interpreter up automatically, so an interpreter that only uv
knows about satisfies the requirement and is reported as `uv managed`.

The Docker engine is a requirement of its own because Docker being installed does not mean
the engine is reachable. On Linux the script distinguishes an engine that is not running
from one your user cannot reach because it is not in the `docker` group, and says which it
is.

## What it installs

Only the missing entries are acted on, and everything that can share a package manager
invocation does. The plan is printed in full and a single question asked before any of it
runs.

### Debian based Linux

| Requirement  | Action                                                          |
|--------------|------------------------------------------------------------------|
| Git          | `apt-get install -y git`                                        |
| PostgreSQL   | `apt-get install -y postgresql`                                 |
| Docker       | `apt-get install -y docker.io`                                  |
| Python 3.14+ | `apt-get install -y python3.14`, or `uv python install 3.14`    |
| uv           | `curl -LsSf https://astral.sh/uv/install.sh \| sh`              |

The apt packages are installed in one `apt-get install` preceded by an `apt-get update`.

Not every Debian or Ubuntu release carries a `python3.14` package. The script checks
whether apt has a candidate for it, and when it does not it installs the interpreter with
`uv python install 3.14` instead, rather than adding a third party archive to the system's
sources. uv is installed with the official installer from `astral.sh`, which is the
upstream supported way to install it on Linux, since it is not carried by apt. `curl` is
added to the apt packages when it is needed for that and is not already present.

uv installs into `~/.local/bin`, which is frequently not on the PATH of the shell that
started the script, so the script adds it to its own PATH for the rest of the run.

When the PostgreSQL service is not running and `systemctl` is available, it is enabled
and started with `systemctl enable --now postgresql`. When the Docker engine is not
running and `systemctl` is available, the engine is enabled and started with
`systemctl enable --now docker`.

### macOS

| Requirement  | Action                                                                             |
|--------------|-------------------------------------------------------------------------------------|
| Homebrew     | The official installer from `raw.githubusercontent.com/Homebrew/install`            |
| Git          | `brew install git`                                                                  |
| Python 3.14+ | `brew install python@3.14`                                                          |
| uv           | `brew install uv`                                                                   |
| PostgreSQL   | `brew install postgresql@18`                                                        |
| Docker       | `brew install --cask docker-desktop`, falling back to the older `docker` cask name |

Homebrew is installed first when it is missing, because macOS does not ship with it and
everything else on this platform is installed through it. The formulae are installed in a
single `brew install`. Docker Desktop is a cask rather than a formula, and the cask was
renamed from `docker` to `docker-desktop`, so the script tries the current name and falls
back to the old one.

When the PostgreSQL service is not running, the script starts it with
`brew services start postgresql@18`. When the Docker engine is not running, the script
opens Docker Desktop with `open -a`. The
engine takes a moment to come up after that, so it may still be reported as not running at
the end of the same run, and Docker Desktop asks for its own permissions the first time it
is opened.

## After installing

Everything is checked again once the plan has run, and the result is printed in full.
A tool installed just now may only appear on the PATH of a **new** shell, so anything
still reported as missing is worth re-checking from a new shell before installing it by
hand.

On Linux, a Docker engine that is running but not reachable by your user is reported with
the command that fixes it:

```shell
sudo usermod -aG docker $USER
```

Group membership is picked up at login, so this takes effect after logging out and back
in. The script prints this rather than running it, because adding a user to the `docker`
group grants that user control of the Docker engine, which is equivalent to root on the
host.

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
password in `data/client/client_config.json`, so `uv run consortium.py client` logs in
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
| Normal | `1` | The platform is unsupported, an option is unknown, the missing-prerequisites prompt was declined, a required tool remains missing, or an attempted sync failed. |
| `--check-only` | `0` | All required tools and services are present. |
| `--check-only` | `1` | A required tool or service is missing. |

`--help` exits `0`. An unsupported platform or unknown option exits `1` in either mode.

During normal execution, a PostgreSQL service or Docker engine that remains unavailable
after the prerequisite steps is a warning rather than a failure. Database setup failures
and account creation failures are reported but do not change the exit status. Without
PostgreSQL reachable, the server still runs persistently against the shipped SQLite
database (falling back to an in-memory SQLite database only if `database` is unset or the
configured database cannot be reached); without Docker, everything except containerized
agent generators still runs. In `--check-only` mode, either unavailable service causes
exit `1`.
