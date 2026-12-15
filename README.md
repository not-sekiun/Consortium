<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" width="75%" srcset="docs/assets/banner_dark_mode.png">
    <source media="(prefers-color-scheme: light)" width="75%" srcset="docs/assets/banner_light_mode.png">
    <img alt="Consortium Logo" src="docs/assets/banner_light_mode.png">
  </picture>
</p>

<p align="center"><b>Modern C2 framework built for extensibility</b></p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.14%2B-306998?logo=python&logoColor=FFD43B" alt="Python Version">
  <img src="https://github.com/not-sekiun/Consortium/actions/workflows/tests.yml/badge.svg" alt="Pytest">
  <a href="https://not-sekiun.github.io/Consortium/">
    <img src="https://img.shields.io/badge/docs-online-green?logo=readthedocs&logoColor=white">
  </a>
  <img src="https://img.shields.io/github/commit-activity/m/not-sekiun/Consortium">
  <a href="https://discord.com/users/395192115996655627">
    <img src="https://img.shields.io/badge/Contact%20me-5865F2?logo=discord&logoColor=white">
  </a>
</p>

<p align="center">
  <a href="https://not-sekiun.github.io/Consortium/">Home</a>
  &nbsp;·&nbsp;
  <a href="https://not-sekiun.github.io/Consortium/getting-started/installation/">Getting Started</a>
  &nbsp;·&nbsp;
  <a href="https://not-sekiun.github.io/Consortium/server-usage/server-usage-overview/">Usage</a>
  &nbsp;·&nbsp;
  <a href="https://not-sekiun.github.io/Consortium/server-api/server-api-overview/">Server API</a>
  &nbsp;·&nbsp;
  <a href="https://not-sekiun.github.io/Consortium/framework-api/framework-api-overview/">Framework API</a>
  &nbsp;·&nbsp;
  <a href="https://not-sekiun.github.io/Consortium/reference/reference-overview/">Reference</a>
</p>

---

<p align="center">
  <img alt="Consortium Client Demo" src="docs/assets/demo.webp" width="75%">
</p>

Consortium is a _programming language agnostic_ and _networking protocol agnostic_
command and control (C2) framework designed to be _collaborative_, _highly extensible_,
and _modular_. It ships with built-in listeners and agents while making it easy to build
custom ones.

> [!CAUTION]
> Consortium is in **active alpha development**: breaking changes may be made at any
> time, features are still incomplete, and some documentation is a work in progress.
> Bug reports and feature requests are welcome via GitHub Issues.

## Features

- **Asynchronous multiplayer/multiserver support**: Multiple clients can connect to the
  same server to share agent sessions, with RBAC permissions controlled via user roles.
- **External and native extensibility**: Automate externally through the **REST API**,
  **WebSocket events API**, or **`consortium.api` Python client**, or write **plugins**
  and **event hooks** that interact directly with the server's internal services.
- **Language-agnostic modular listener-agent design**: Ships with built-in listeners and
  agents while supporting custom agents in any language and custom listeners natively in
  Python or over the REST API.

## Getting Started

The **automatic install script** is the recommended way to install Consortium for most
users unless you specifically need **Docker containerization**.

### Automatic Install (Recommended)

Installs missing prerequisites, prompts to clone Consortium into `./Consortium`, syncs
dependencies, and offers to create an initial `admin` account backed by the default
local SQLite database (`data/server/consortium.db`).

**Linux (Debian-based) and macOS** (run as your normal user, not with `sudo`):

```bash
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
```

**Windows (PowerShell):**

```powershell
irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
```

Start the server, then connect with the client from a second terminal:

```bash
cd Consortium
uv run consortium.py server
```

```bash
cd Consortium
uv run consortium.py client
```

> [!TIP]
> Pass `--with-postgres` (`-WithPostgres` on Windows) to install and configure a local
> PostgreSQL database instead of SQLite, `--skip-docker` (`-SkipDocker`) to skip Docker,
> or `--help` (`-Help`) to list all options.
>
> Prefer to install dependencies by hand? Follow the
> [Manual Installation guide](https://not-sekiun.github.io/Consortium/getting-started/installation/#manual-install).

### Docker Install

Use Docker if you need containerization—it runs the server with a PostgreSQL 18 database
and a Docker-in-Docker agent builder (requires only Docker and Git on the host):

```bash
git clone https://github.com/not-sekiun/Consortium.git
cd Consortium
docker compose up -d --build
```

Once `docker compose ps` reports `server` as `healthy`, create the first administrator
account (prompts for a password), save the same password in
`data/client/client_config.json`, and connect with the client:

```bash
docker compose exec server python /consortium/consortium.py account create admin --role ADMIN
docker compose run --rm client
```

See the [Docker Installation guide](https://not-sekiun.github.io/Consortium/getting-started/installation/#docker-install)
for publishing listener ports, updating, and container details.

## Documentation

- **Full documentation**: [not-sekiun.github.io/Consortium](https://not-sekiun.github.io/Consortium/)
  (installation, quick start, usage guides, APIs, and reference).
- **REST API**: Interactive Swagger UI (`/docs`) and ReDoc (`/redoc`) are available at
  `http://localhost:9999` while the server is running.
- **In-client help**: Type `help`, `help <command>`, or `<command> -h` inside the client.

## Contributing

Code contributions are not currently being accepted while the codebase is in alpha, but
feature requests and bug reports are welcome via GitHub Issues.

## Credits

Built with [FastAPI](https://github.com/fastapi/fastapi),
[prompt-toolkit](https://github.com/prompt-toolkit/python-prompt-toolkit),
[Rich](https://github.com/Textualize/rich), and
[websockets](https://github.com/python-websockets/websockets).

Inspired by [Empire](https://github.com/BC-SECURITY/Empire),
[Mythic](https://github.com/its-a-feature/Mythic), and
[Cobalt Strike](https://www.cobaltstrike.com/).
