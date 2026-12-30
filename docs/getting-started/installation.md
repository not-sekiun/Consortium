# Installation

=== "Linux and macOS"

    ```shell
    curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
    ```

=== "Windows"

    ```powershell
    irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
    ```

The script shows what it will install and asks before installing it. Run it as your normal
user, not with `sudo`. It supports Windows, macOS and Debian-based Linux. On anything else,
use [Docker](#docker-install) or [install manually](#manual-install).

If a tool is still reported as missing after it was installed, open a new terminal and run
the script again.

**Next:** [start the server and connect to it](quick-start.md).

## Docker install

Needs [Docker](https://docs.docker.com/get-started/get-docker/) with Compose v2, and
[Git](https://git-scm.com/downloads).

```shell
git clone https://github.com/not-sekiun/Consortium
cd Consortium
docker compose up -d --build
```

Listeners need their ports published before you can reach them. See
[Running the Server in Docker](../server-usage/running-the-server-in-docker.md) for this
and the other differences from a local install.

**Next:** once `docker compose ps` shows the server as `healthy`,
[create an account and connect](quick-start.md#create-the-first-account).

## Manual install

Needs [Python 3.15 or newer](https://www.python.org/downloads/),
[Git](https://git-scm.com/downloads) and
[uv](https://docs.astral.sh/uv/getting-started/installation/).

```shell
git clone https://github.com/not-sekiun/Consortium
cd Consortium
uv sync --all-packages
```

Some setups need one more tool:

- [Docker](https://docs.docker.com/get-started/get-docker/), to build agents that compile
  in a container.
- [Rust](https://www.rust-lang.org/tools/install), on Linux with a glibc older than 2.39,
  such as Debian 12 and Ubuntu 22.04. The `orjson` dependency is compiled there.

**Next:** [start the server and connect to it](quick-start.md).

## Optional extras

- **Installer options**, such as unattended installs or another folder: see
  [`install.sh`](../scripts/install-sh.md#options) and
  [`install.ps1`](../scripts/install-ps1.md#options).
- **PostgreSQL** instead of the default SQLite database: see
  [Using PostgreSQL](../server-usage/server-configuration.md#using-postgresql).
- **The agentic harness**: see
  [Installing backend dependencies](../harness-usage/harness-usage-overview.md#installing-backend-dependencies).
- **Working on Consortium itself**: see [Development Setup](development-setup.md).
