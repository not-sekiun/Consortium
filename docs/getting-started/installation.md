# Installation

Consortium can be installed locally on the host (either **automatically** with the
platform install script or **manually**) or run in **Docker**.

The **[automatic install](#automatic-install-recommended)** is the recommended path for
most users unless you specifically need **[Docker containerization](#docker-install)**.

|                            | [Automatic install](#automatic-install-recommended) *(Recommended)* | [Manual install](#manual-install)              | [Docker install](#docker-install)                             |
|----------------------------|---------------------------------------------------------------------|------------------------------------------------|---------------------------------------------------------------|
| Runs                       | Directly on the host                                                | Directly on the host                           | Server in a container, client on demand                       |
| Setup                      | Automated by platform install script                                | Prerequisites and setup done by hand           | Built and orchestrated via Docker Compose                     |
| Requires                   | `winget` (Windows), `apt` (Debian-based Linux), or macOS            | Python 3.15+, `uv`, Git, Docker *(optional)*   | Docker, Git                                                   |
| Database                   | Persistent SQLite by default (`--with-postgres` for PostgreSQL)     | Persistent SQLite by default (PostgreSQL optional) | PostgreSQL 18 (`postgres` service)                        |
| Extension dependencies     | Synced into the local environment                                   | Synced into the local environment              | Bundled ones built into the image, added ones synced on start |
| Framework reloading (`-r`) | Supported                                                           | Supported                                      | Not supported                                                 |
| Listener ports             | Bound directly on the host                                          | Bound directly on the host                     | Published from the container                                  |

- **[Automatic install](#automatic-install-recommended)** is the recommended way to run
  Consortium for both daily use and development: source changes take effect immediately,
  framework reloading (`-r`) works, listener ports bind directly on the host, and the
  script handles prerequisites, cloning, dependency syncing, and initial account setup.
- **[Manual install](#manual-install)** produces the same local host installation if your
  platform is not supported by the install scripts (such as a non-Debian Linux
  distribution) or you prefer to install prerequisites and configure everything by hand.
- **[Docker install](#docker-install)** is the right fit when you need containerization, for
  example, running a server without provisioning Python on the host, or wanting a
  self-contained stack with PostgreSQL and a Docker-in-Docker agent builder. Writing
  extensions works with either a local or Docker install.

Local and Docker installs in the same checkout share configuration and repository
files under `data/`. By default they use separate databases. A local install uses
SQLite at `data/server/consortium.db`. Docker Compose sets `CONSORTIUM_DATABASE_URL`
to use the `postgres` service, whose data lives in the `postgres-data` volume.

The database holds accounts, roles, extension data and repository metadata. A file
tracked in one database can appear [untracked](../cli-usage/managing-repositories.md#entries)
in the other. Check which database you are using before deleting untracked files.

## Automatic install (Recommended)

The install scripts carry out a local install for you: they check which prerequisites are
present and which are missing, show the commands they intend to run, ask before installing
missing tools (using **winget** on Windows, **apt** on Debian based Linux, and **Homebrew**
on macOS), prompt to clone Consortium into `./Consortium` when run outside a checkout,
offer to install dependencies with `uv sync --all-packages`, and offer to create an initial
`admin` account with its credentials saved in `data/client/client_config.yaml`.

Local installs use the shipped SQLite database (`data/server/consortium.db`) by default.
Pass `--with-postgres` (`-WithPostgres` on Windows) to also install PostgreSQL, provision
the `consortium` role and database, and configure `data/server/server_config.yaml` to use
it.

1. Run the installer for your platform:

    === "Linux and macOS"

        ```shell
        curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
        ```

        Run it as your normal user rather than with `sudo`. On Linux it calls `sudo`
        itself for the `apt` steps, and Homebrew refuses to run as root.

    === "Windows"

        ```powershell
        irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
        ```

    If you already cloned the repository, you can run `bash scripts/install.sh` or
    `powershell -ExecutionPolicy Bypass -File scripts\install.ps1` directly from the
    repository root and the script will detect the existing checkout without cloning.

2. Start the server, then connect to it with the client from a second terminal:

    ```shell
    cd Consortium
    uv run consortium.py server
    ```

    ```shell
    cd Consortium
    uv run consortium.py client
    ```

    If you declined or skipped the script's account-creation prompt, create the first
    administrator account and set its password in `data/client/client_config.yaml` before
    connecting (see [Manual install](#manual-install)).

### Passing flags to the remote installer

=== "Linux and macOS"

    ```shell
    # Show all available options
    curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --help

    # Install with local PostgreSQL instead of SQLite
    curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --with-postgres

    # Unattended install without Docker into a custom directory
    curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash -s -- --yes --skip-docker --dir ~/consortium
    ```

=== "Windows"

    ```powershell
    # Show all available options
    & ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -Help

    # Install with local PostgreSQL instead of SQLite
    & ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -WithPostgres

    # Unattended install without Docker into a custom directory
    & ([scriptblock]::Create((irm https://not-sekiun.github.io/Consortium/install.ps1))) -Yes -SkipDocker -InstallDir C:\consortium
    ```

See [`install.sh`](../scripts/install-sh.md) and [`install.ps1`](../scripts/install-ps1.md)
for the full list of options, environment overrides, and what each script installs.

!!! note
    A tool installed just now often only appears on the PATH of a **new** terminal. If the
    script still reports it as missing, open a new terminal and run the script again
    before installing it by hand.

## Manual install

Follow these steps if you are on a platform not covered by the
[automatic install scripts](#automatic-install-recommended) (such as a non-Debian Linux
distribution) or prefer to install prerequisites and configure Consortium by hand.

### Prerequisites

!!! important
    Consortium requires **Python 3.15 or newer**, and only supports
    [Python versions](https://devguide.python.org/versions/#versions) from 3.15 onwards
    that have not reached end-of-life.

- [Python (3.15 or newer)](https://www.python.org/downloads/)
- [Git](https://git-scm.com/downloads)
- [uv](https://docs.astral.sh/uv/getting-started/installation/), which manages
  Consortium's Python dependencies.
- [PostgreSQL](https://www.postgresql.org/download/) *(optional)*: the shipped
  configuration in `data/server/server_config.yaml` uses a persistent SQLite database at
  `data/server/consortium.db`, so no separate database server is required. Install
  PostgreSQL if you prefer to run the server against a PostgreSQL database (as the
  [Docker install](#docker-install) does). If `server.database.url` is unset, the server
  uses an ephemeral in-memory SQLite database. If connecting to the configured database
  fails, the server does not start (see
  [Database](../server-usage/server-configuration.md#database)).
- [Docker](https://docs.docker.com/get-started/get-docker/): Docker Engine on Linux, or
  Docker Desktop on Windows and macOS. Only bundled agent generators that compile their
  payloads inside a container need it. Everything else runs without it, and a generator
  that needs a missing engine fails with an explanatory error.
- [Rust](https://www.rust-lang.org/tools/install), only on Linux distributions with a glibc
  older than 2.39, such as Debian 12 and Ubuntu 22.04. The `orjson` dependency has no
  prebuilt package for them on Python 3.15, so `uv` compiles it. The
  [Docker install](#docker-install) does not need it.

!!! important
    Make sure that all the installed tools are visible on your system's PATH, and that
    the Docker engine is running before starting an agent generator that needs it.

### Installing Consortium

1. Clone the repository and install base dependencies along with extension dependencies
   using `uv`.
    ```shell
    git clone https://github.com/not-sekiun/Consortium
    cd Consortium
    uv sync --all-packages
    ```
2. Start the server first.
    ```shell
    uv run consortium.py server
    ```
    By default, the server uses the persistent SQLite database at
    `data/server/consortium.db` configured in `data/server/server_config.yaml`. To use
    PostgreSQL instead, provision a role and database in `psql` (for example
    `CREATE ROLE consortium WITH LOGIN PASSWORD 'consortium';` and
    `CREATE DATABASE consortium OWNER consortium;`) and set its SQLAlchemy async URL
    (`postgresql+asyncpg://consortium:consortium@127.0.0.1:5432/consortium`) in
    the `server.database.url` setting of `data/server/server_config.yaml` or in `CONSORTIUM_DATABASE_URL`.
    The [install scripts](#automatic-install-recommended) can automate that PostgreSQL
    setup when run with `--with-postgres` (`-WithPostgres` on Windows).
3. Create the first administrator account. A new persistent database has no user accounts,
   so create one in a separate terminal (the command prompts for a password):
    ```shell
    uv run consortium.py account create admin --role ADMIN
    ```
    Then set the same password in `data/client/client_config.yaml`, which the client uses
    to log in.

    !!! note
        You can skip this step if you used an [install script](#automatic-install-recommended) and
        accepted its account-creation prompt, or if the server is running against an
        in-memory database. In that mode the server creates the
        [configured administrator](../server-usage/server-usage-overview.md#in-memory-database-account)
        at startup.
4. Connect to the server locally using the CLI client.
    ```shell
    uv run consortium.py client
    ```

For extension dependencies see
[Installing Extension Dependencies](#installing-extension-dependencies), and for
configuring the server and client see
[Server Usage](../server-usage/server-usage-overview.md) and
[Client Usage](../client-usage/client-usage-overview.md).

## Docker install

Use the Docker install when you need containerization, for example running the server
without provisioning Python or `uv` on the host.

### Prerequisites

- [Docker](https://docs.docker.com/get-started/get-docker/): Docker Engine on Linux, or
  Docker Desktop on Windows and macOS. Docker Compose v2 is included with both.
- [Git](https://git-scm.com/downloads)

Python and uv are **not** required on the host. Both are provided inside the image.

### Installing Consortium

1. Clone the repository.
    ```shell
    git clone https://github.com/not-sekiun/Consortium
    cd Consortium
    ```
2. Build the image and start the stack.
    ```shell
    docker compose up -d --build
    ```
    This starts the server, a PostgreSQL 18 database (`postgres`), and the `dind` builder
    engine it compiles agents with (see
    [Building agents that compile in containers](#building-agents-that-compile-in-containers)).
    The server is ready once its health check reports `healthy`, which you can watch with
    `docker compose ps`.
3. Create the first administrator account. A new persistent database has no user accounts
   (only in-memory databases get an administrator automatically). Once the server is
   `healthy`, run the following command, which prompts for a password:
    ```shell
    docker compose exec server python /consortium/consortium.py account create admin --role ADMIN
    ```
    Set the same password in `data/client/client_config.yaml`, which the client uses to log
    in.
4. Connect to the server with the CLI client, which runs in a container of its own from
   the same image.
    ```shell
    docker compose run --rm client
    ```
    `docker compose up` never starts the client: it needs an interactive terminal, which
    only `docker compose run` provides.

!!! important "The containerized client only sees what is mounted into it"
    Downloads with no `-o` path and relative upload paths use `/consortium/workspace`,
    which is `./workspace` on your host. Files written anywhere else in the container are
    lost when the client exits, uploads can only read files inside a mounted directory,
    and `exec` runs in the container's shell rather than your host's. See
    [Running the Client in Docker](../client-usage/running-the-client-in-docker.md) for
    the full set of differences.

Useful follow-up commands:

```shell
docker compose logs -f server   # follow the server's log output
docker compose ps               # show container and health status
docker compose down             # stop the stack, leaving data/ intact
```

### What the Compose stack does

- **Configuration, state, and extensions live on the host.** `data/` and
  `consortium/extensions/` are bind mounted, so the server reads the same configuration
  files a local install uses, everything it writes survives `docker compose down`, and
  extensions you add or edit take effect on the next server start. See
  [Adding extensions](#adding-extensions).
- **Database state persists in the `postgres-data` volume.** The `postgres` service
  runs PostgreSQL 18 and the server connects to it via `CONSORTIUM_DATABASE_URL`
  (overriding the SQLite URL in `data/server/server_config.yaml`). Credentials
  default to `consortium` / `consortium` and can be overridden with `POSTGRES_USER`,
  `POSTGRES_PASSWORD`, and `POSTGRES_DB` in a `.env` file beside `docker-compose.yml`.
- **The API is published on port 9999.** The REST API and the Events WebSocket API are
  reachable at `127.0.0.1:9999`.
- **The client exchanges files through `workspace/`**, which is bind mounted into the
  client container as its working directory.
- **The client shares the server's network**, so a `data/client/client_config.yaml`
  pointing at `127.0.0.1` works both in a container and on the host.
- **Agent builds run on their own Docker engine**, provided by the `dind` service. The
  host's engine is never involved.

!!! important
    `server.local_host` in `data/server/server_config.yaml` must be `0.0.0.0` for the published
    port to work. Binding to `127.0.0.1` restricts the server to the container's own
    loopback interface, which is not reachable from the host.

### Listener ports

Published ports are fixed when a container starts, but listeners bind their ports later,
while the server is running. A listener on a port that was not published is only
reachable from inside the container.

To use listeners, publish the range of ports you intend to create them on by uncommenting
and adjusting the range in `docker-compose.yml`, then recreate the server.

```yaml title="docker-compose.yml"
    ports:
      - "9999:9999"
      - "8080-8090:8080-8090"
```

This constraint does not apply to a local install, where listeners bind host ports
directly.

### Building agents that compile in containers

Agent generators that compile their payloads in a container need a Docker engine to build
on. The Compose stack runs one in the `dind` service and points the server at it with
`DOCKER_HOST=tcp://dind:2375`, so no extra setup is required and the same
`docker compose up -d` works on Linux, Windows, and macOS.

!!! note
    The builder's image cache lives in the `builder-cache` volume, so the first agent
    build downloads its base image before compiling and later builds reuse it. The volume
    is removed only by `docker compose down -v`.

!!! warning
    The `dind` service runs privileged, which it requires in order to run an engine of
    its own. A privileged container is not fully isolated from the host, but unlike a
    mounted Docker socket it grants no control over the host's engine. Switching its
    image to `docker:dind-rootless` narrows this further, at the cost of a slower storage
    driver.

To build on a different engine, such as a shared build server, repoint `DOCKER_HOST`:

```yaml title="docker-compose.yml"
    environment:
      - DOCKER_HOST=tcp://builder.internal:2375
```

If you do not intend to build these agents, delete the `dind` service from
`docker-compose.yml` along with the server's `DOCKER_HOST` entry and only the `dind`
entry under `depends_on`. Preserve the `postgres` dependency and its
`condition: service_healthy` setting.

### Adding extensions

`consortium/extensions/` is bind mounted, so adding an extension is the same as on a
local install: drop its directory anywhere under `consortium/extensions/` on the host
(the `type` in its `manifest.json` sets its kind; the per-type folders are a convention)
and restart the server, which syncs any dependencies it declares as part of that restart.

```shell
docker compose restart server
```

!!! note
    Editing an extension's source, its manifest, or the Dockerfile a containerized agent
    generator builds with only needs this restart too. Changes to the framework or server
    code are baked into the image and need `docker compose up -d --build server`.

## Installing Extension Dependencies

!!! note
    This section applies to local installs (automatic or manual). In a Docker install,
    every bundled extension's dependencies are already built into the image, and
    extensions you add later are synced automatically when the server starts.

Consortium ships with a set of default extensions that extend the framework. They live in
`consortium/extensions` and come in five types: **listeners**, **agents**,
**agent-handlers**, **plugins** and **event-hooks**.

An extension that needs its own third-party Python packages declares them in a
`pyproject.toml` of its own and is registered as a `uv` workspace member, so syncing the
whole workspace with `--all-packages` installs the base framework dependencies **and**
the dependencies of every bundled extension in one step.

```shell
uv sync --all-packages
```

!!! important
    An extension will **not load** if its declared Python dependencies are not installed
    in your environment. If you find a default extension is missing at runtime, make
    sure you synced the workspace with `--all-packages` so its package dependencies were
    installed.

To install the dependencies for only a **particular** extension, sync just that workspace
package with `--package`, passing the name declared in that extension's own
`pyproject.toml` (`[project].name`). Several can be synced at once by passing the flag
more than once.

```shell
uv sync --package <extension-package-name>
```

## Installing the Agentic Harness

The optional agentic harness (`consortium harness`) uses separate `uv` dependency groups
so LLM dependencies are not installed unless you need them. Install the group matching
your model backend:

```shell
uv sync --all-packages --group harness-ollama      # Local Ollama backend
uv sync --all-packages --group harness-openai      # OpenAI backend (requires OPENAI_API_KEY)
uv sync --all-packages --group harness-anthropic   # Anthropic backend (requires ANTHROPIC_API_KEY)
```

See [Harness Usage Overview](../harness-usage/harness-usage-overview.md) for configuration
and usage details.

## Installing Consortium for Development

If you want to contribute to the development of Consortium, you need to additionally
install the development group dependencies and the pre-commit hooks.

1. Complete a local install using the
   [Automatic install](#automatic-install-recommended) or
   [Manual install](#manual-install) steps above.
2. Install the development dependencies using `uv`.
    ```shell
    uv sync --all-packages --group dev
    ```
3. Install pre-commit hooks.
    ```shell
    uv run pre-commit install
    ```

## Installing Consortium with local documentation hosting via Zensical

If you want to host the documentation locally using Zensical, you need to additionally
install the documentation group dependencies.

1. Complete a local install using the
   [Automatic install](#automatic-install-recommended) or
   [Manual install](#manual-install) steps above.
2. Install the documentation dependencies using `uv`.
    ```shell
    uv sync --all-packages --group docs
    ```
3. Serve the documentation locally.
    ```shell
    uv run zensical serve
    ```
