<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" width="75%" srcset="docs/assets/banner_dark_mode.png">
    <source media="(prefers-color-scheme: light)" width="75%" srcset="docs/assets/banner_light_mode.png">
    <img alt="Consortium Logo" src="docs/assets/banner_light_mode.png">
  </picture>
</p>

<p align="center"><b>Collaborative, extensible, language-and-protocol agnostic C2 framework built for the agentic era.</b></p>

<p align="center">
  <img src="https://img.shields.io/badge/python-3.15%2B-306998?logo=python&logoColor=FFD43B" alt="Python Version">
  <img src="https://github.com/not-sekiun/Consortium/actions/workflows/tests.yml/badge.svg" alt="Pytest">
  <a href="https://not-sekiun.github.io/Consortium/">
    <img src="https://img.shields.io/badge/docs-online-green?logo=readthedocs&logoColor=white">
  </a>
  <a href="LICENSE.md">
    <img src="https://img.shields.io/github/license/not-sekiun/Consortium" alt="License">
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
  <img alt="Consortium Agentic Harness Demo" src="docs/assets/harness_demo.webp" width="100%">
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

- **Agentic harness with human-in-the-loop control**: Drive operations through the
  bundled [agentic harness](https://not-sekiun.github.io/Consortium/harness-usage/harness-usage-overview/)
  with configurable LLM providers, [permission policies](https://not-sekiun.github.io/Consortium/harness-usage/permissions/),
  interactive approval prompts, and an [audit log](https://not-sekiun.github.io/Consortium/harness-usage/audit-log/).
- **Asynchronous multiplayer/multiserver support**: Multiple clients can connect to the
  same server to share agent sessions, with [RBAC permissions](https://not-sekiun.github.io/Consortium/server-usage/roles-and-permissions/)
  controlled via user roles and [client sessions](https://not-sekiun.github.io/Consortium/client-usage/client-sessions/managing-client-sessions/)
  across multiple servers.
- **External and native extensibility**: Automate externally through the
  [**REST API**](https://not-sekiun.github.io/Consortium/server-api/rest-api/rest-api-overview/),
  [**WebSocket events API**](https://not-sekiun.github.io/Consortium/server-api/events-websockets-api/events-websocket-api-overview/),
  or [**`consortium.api` Python client**](https://not-sekiun.github.io/Consortium/server-api/python-client/python-client-overview/),
  or write [**plugins**](https://not-sekiun.github.io/Consortium/framework-api/plugins/plugins-overview/)
  and [**event hooks**](https://not-sekiun.github.io/Consortium/framework-api/event-hooks/event-hooks-overview/)
  that use the [services exposed to extensions](https://not-sekiun.github.io/Consortium/reference/services/services-overview/).
- **Language-agnostic modular listener-agent design**: Ships with
  [built-in listeners and agents](https://not-sekiun.github.io/Consortium/built-in-extensions/built-in-extensions-overview/)
  while supporting [custom agents](https://not-sekiun.github.io/Consortium/framework-api/agents/agents-overview/)
  and [custom listeners](https://not-sekiun.github.io/Consortium/framework-api/listeners/listeners-overview/)
  natively in Python or in any language over [gRPC remote providers](https://not-sekiun.github.io/Consortium/server-api/remote-providers-api/remote-providers-grpc-api-overview/).

## Getting Started

Run the automatic install script (recommended unless you need Docker containerization):

```bash
# Linux (Debian-based) and macOS
curl -fsSL https://not-sekiun.github.io/Consortium/install.sh | bash
```

```powershell
# Windows (PowerShell)
irm https://not-sekiun.github.io/Consortium/install.ps1 | iex
```

Then start the server and connect with the client in a second terminal:

```bash
cd Consortium
uv run consortium.py server
```

```bash
cd Consortium
uv run consortium.py client
```

For installer options, [Docker installation](https://not-sekiun.github.io/Consortium/getting-started/installation/#docker-install),
[manual installation](https://not-sekiun.github.io/Consortium/getting-started/installation/#manual-install),
updating, and walkthroughs, see the
[Getting Started documentation](https://not-sekiun.github.io/Consortium/getting-started/installation/).

## Documentation

Full documentation lives at **[not-sekiun.github.io/Consortium](https://not-sekiun.github.io/Consortium/)**:

- **[Getting Started](https://not-sekiun.github.io/Consortium/getting-started/installation/)**: Installation, quick start, and updating.
- **[Usage Guides](https://not-sekiun.github.io/Consortium/server-usage/server-usage-overview/)**: Server, client, CLI, agentic harness, and scripts.
- **[Server API](https://not-sekiun.github.io/Consortium/server-api/server-api-overview/)**: REST API (also served live at `/docs` and `/redoc`), WebSocket events API, and `consortium.api` Python client.
- **[Framework API & Reference](https://not-sekiun.github.io/Consortium/framework-api/framework-api-overview/)**: Building custom listeners, agents, agent handlers, plugins, and event hooks, plus the full [API reference](https://not-sekiun.github.io/Consortium/reference/reference-overview/).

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
