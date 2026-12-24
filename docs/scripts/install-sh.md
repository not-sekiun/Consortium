# install.sh

`install.sh` installs the prerequisites for a local Consortium install on Debian based
Linux and on macOS. It checks what is already present, reports what is missing, prints the
exact commands it intends to run, asks for permission, installs the missing pieces with
the platform's package manager, clones Consortium into `./Consortium` (with permission)
when run outside an existing checkout, and then offers to install dependencies with
`uv sync --all-packages` and create an initial administrator account.

Local installs use the shipped SQLite database (`data/server/consortium.db`) by default.
Pass `--with-postgres` to also install PostgreSQL, create the `consortium` role and
database, and configure `data/server/server_config.yaml` to use PostgreSQL.

The script only ever adds tools. It does not upgrade, reconfigure, or remove anything that
is already installed.

| Platform           | Package manager                                          |
|--------------------|----------------------------------------------------------|
| Debian based Linux | `apt`, with `sudo` for the steps that need root          |
| macOS              | Homebrew, installed first when it is not already present |

Only `apt` is supported on Linux. On any other distribution the script stops and says so
rather than guessing at a package manager, leaving you to install the prerequisites with
the one your distribution uses. Any other operating system stops the same way, and Windows
is pointed at [`install.ps1`](install-ps1.md).

## Running the script

### Remote one-liner (Recommended)

```shell
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
```

Pass flags through `bash -s --`:

```shell
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --help
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --with-postgres
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --yes --skip-docker --dir ~/consortium
```

When run outside a Consortium checkout, the script asks for permission before cloning into
`./Consortium` (or the directory passed to `--dir`). Interactive prompts read from
`/dev/tty`, so confirmation prompts still work when piped from `curl`.

### From an existing checkout

Run it from the repository root, as your normal user:

```shell
bash scripts/install.sh
```

When run inside an existing Consortium checkout (or when the current directory or
`./Consortium` already contains `consortium.py` and `pyproject.toml`), the script uses
that checkout directly without cloning.

Do not run it with `sudo`. On Linux it calls `sudo` itself for the `apt` steps and asks
for a password when one is needed, which keeps the tools that install per user (`uv`, and
any interpreter `uv` manages) belonging to your account. On macOS Homebrew refuses to run
as root altogether.

### Options

| Option               | Effect                                                                                                    |
|----------------------|-----------------------------------------------------------------------------------------------------------|
| `-y`, `--yes`        | Answer yes to every prompt, for an unattended run. Also installs Homebrew in its `NONINTERACTIVE` mode.   |
| `-c`, `--check-only` | Report what is found and what is missing, then exit without installing or cloning anything.               |
| `--with-postgres`    | Also install PostgreSQL, create the `consortium` role/database, and configure `data/server/server_config.yaml` to use it. |
| `--skip-docker`      | Skip checking and installing Docker (only needed for agent generators that compile payloads in containers). |
| `--skip-sync`        | Do not offer to run `uv sync --all-packages` once the prerequisites and repository are in place.          |
| `--dir <path>`       | Directory to clone Consortium into when run outside a checkout (default: `./Consortium`).                 |
| `-h`, `--help`       | Print usage and all available flags, then exit.                                                           |

### Environment overrides

| Variable                   | Equivalent option              |
|----------------------------|--------------------------------|
| `CONSORTIUM_YES=1`         | `--yes`                        |
| `CONSORTIUM_CHECK_ONLY=1`  | `--check-only`                 |
| `CONSORTIUM_WITH_POSTGRES=1` | `--with-postgres`            |
| `CONSORTIUM_SKIP_DOCKER=1` | `--skip-docker`                |
| `CONSORTIUM_SKIP_SYNC=1`   | `--skip-sync`                  |
| `CONSORTIUM_INSTALL_DIR`   | `--dir`                        |
| `CONSORTIUM_REPO_URL`      | Override the Git clone URL     |
| `CONSORTIUM_BRANCH`        | Clone a specific branch or tag |

Without `--yes`, a run with no controlling terminal (a non-interactive CI job or
provisioning step) declines every prompt rather than hanging. Declining the
missing-prerequisites or repository-clone prompt exits `1`; declining optional dependency
sync, PostgreSQL setup, or account creation does not cause failure.

## What it checks for

| Requirement    | Included when       | How it is detected                                                                   |
|----------------|---------------------|--------------------------------------------------------------------------------------|
| Homebrew       | macOS only          | `brew` on PATH, or an install under `/opt/homebrew` or `/usr/local`                  |
| Git            | Always              | `git --version`                                                                      |
| Python 3.14+   | Always              | `python3.14`, `python3`, then `python`, falling back to a `uv` managed interpreter   |
| uv             | Always              | `uv --version`                                                                       |
| PostgreSQL     | `--with-postgres`   | `psql --version` (also checking Homebrew's keg-only `postgresql@*` prefixes on macOS) |
| PostgreSQL svc | `--with-postgres`   | `pg_isready` succeeding against a running PostgreSQL service                         |
| Docker         | Unless `--skip-docker` | `docker --version`                                                                |
| Docker engine  | Unless `--skip-docker` | `docker info` succeeding, which only happens against a running engine             |

Homebrew does not add itself to the PATH of a shell that is already running, so the script
looks for it under both of its usual prefixes (Apple silicon first, then Intel) and loads
its environment with `brew shellenv` when it finds one there.

A Python older than 3.14 is reported as missing, with the version that was found named in
the report so it is clear why. `uv` can manage interpreters itself, and `uv run` and
`uv sync` pick a managed interpreter up automatically, so an interpreter that only `uv`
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

| Requirement  | Action                                                       |
|--------------|--------------------------------------------------------------|
| Git          | `apt-get install -y git`                                     |
| PostgreSQL   | `apt-get install -y postgresql` (with `--with-postgres`)     |
| Docker       | `apt-get install -y docker.io` (unless `--skip-docker`)      |
| Python 3.14+ | `apt-get install -y python3.14`, or `uv python install 3.14` |
| uv           | `curl -LsSf https://astral.sh/uv/install.sh \| sh`           |

The apt packages are installed in one `apt-get install` preceded by an `apt-get update`.

Not every Debian or Ubuntu release carries a `python3.14` package. The script checks
whether apt has a candidate for it, and when it does not it installs the interpreter with
`uv python install 3.14` instead, rather than adding a third party archive to the system's
sources. `uv` is installed with the official installer from `astral.sh`, which is the
upstream supported way to install it on Linux, since it is not carried by apt. `curl` is
added to the apt packages when it is needed for that and is not already present.

`uv` installs into `~/.local/bin`, which is frequently not on the PATH of the shell that
started the script, so the script adds it to its own PATH for the rest of the run.

When `--with-postgres` is set and the PostgreSQL service is not running (and `systemctl`
is available), it is enabled and started with `systemctl enable --now postgresql`. Unless
`--skip-docker` is set, when the Docker engine is not running and `systemctl` is
available, the engine is enabled and started with `systemctl enable --now docker`.

### macOS

| Requirement  | Action                                                                             |
|--------------|------------------------------------------------------------------------------------|
| Homebrew     | The official installer from `raw.githubusercontent.com/Homebrew/install`           |
| Git          | `brew install git`                                                                 |
| Python 3.14+ | `brew install python@3.14`                                                         |
| uv           | `brew install uv`                                                                  |
| PostgreSQL   | `brew install postgresql@18` (with `--with-postgres`)                              |
| Docker       | `brew install --cask docker-desktop`, falling back to `docker` (unless `--skip-docker`) |

Homebrew is installed first when it is missing, because macOS does not ship with it and
everything else on this platform is installed through it. The formulae are installed in a
single `brew install`.

When `--with-postgres` is set and PostgreSQL is not running, the script starts it with
`brew services start postgresql@18`. Unless `--skip-docker` is set, when the Docker engine
is not running, the script opens Docker Desktop with `open -a`.

## After installing

Everything is checked again once the plan has run, and the result is printed in full. A
tool installed just now may only appear on the PATH of a **new** shell, so anything still
reported as missing is worth re-checking from a new shell before installing it by hand.

On Linux, a Docker engine that is running but not reachable by your user is reported with
the command that fixes it:

```shell
sudo usermod -aG docker $USER
```

Group membership is picked up at login, so this takes effect after logging out and back
in. The script prints this rather than running it, because adding a user to the `docker`
group grants that user control of the Docker engine, which is equivalent to root on the
host.

Once prerequisites are ready:

1. If run outside an existing checkout, the script asks for permission and clones
   Consortium into `./Consortium` (or `--dir`).
2. Unless `--skip-sync` is passed, the script offers to run `uv sync --all-packages` in
   the repository root to install the framework and bundled extension dependencies.
3. If `--with-postgres` was passed and PostgreSQL is running, the script offers to create
   the `consortium` role (password `consortium`) and `consortium` database, and updates
   `server.database.url` in `data/server/server_config.yaml` to
   `postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium`.
4. With the environment synced and database ready (SQLite by default, or PostgreSQL when
   `--with-postgres` succeeded), the script offers to create an administrator account
   `admin` with the `ADMIN` role and a generated password, and saves those credentials in
   `data/client/client_config.yaml` so `uv run consortium.py client` logs in without
   further setup. If the account already exists, nothing is changed.

## Exit codes

| Mode           | Code | Meaning                                                                                                                               |
|----------------|------|---------------------------------------------------------------------------------------------------------------------------------------|
| Normal         | `0`  | Required tools are present; repository is ready; sync succeeded, was declined, or was skipped. Optional database/account steps may be declined. |
| Normal         | `1`  | The platform is unsupported, an option is unknown, the missing-prerequisites or clone prompt was declined, a required tool remains missing, or an attempted clone/sync failed. |
| `--check-only` | `0`  | All checked tools and services are present.                                                                                           |
| `--check-only` | `1`  | A checked tool or service is missing.                                                                                                 |

`--help` exits `0`. During normal execution, an unavailable Docker engine or (with
`--with-postgres`) an unavailable PostgreSQL service is reported as a warning rather than
a failure. In `--check-only` mode, any missing checked service causes exit `1`.
