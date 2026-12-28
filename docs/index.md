---
hide:
    - navigation
    - toc
    - footer
---

# Home

![Consortium Logo](assets/banner_light_mode.png#only-light){ width="75%" }
![Consortium Logo](assets/banner_dark_mode.png#only-dark){ width="75%" }
{ style="text-align: center;" }

<p style="text-align: center;"><i>Modern C2 framework built for extensibility</i></p>

---

Consortium is a _programming language agnostic_ and _networking protocol agnostic_
command and control (C2) framework designed to be _collaborative_, _highly extensible_,
and _modular_. It ships with built-in listeners and agents while making it easy to build
custom ones.

!!! warning
    Consortium is in **active alpha development**: breaking changes may be made at any
    time, features are still incomplete, and some documentation is a work in progress.
    Bug reports and feature requests are welcome via GitHub Issues.

<div class="grid cards" markdown>

-   __Getting Started__

    ---

    - [Install Consortium](getting-started/installation.md) (recommended via the
      [automatic install script](getting-started/installation.md#automatic-install-recommended),
      or with [Docker](getting-started/installation.md#docker-install) if you need
      containerization) and get the framework
      [up and running](getting-started/quick-start.md).
    - Explore the high level usage of the framework through the
      [Consortium client](client-usage/client-usage-overview.md) or the experimental
      [agentic harness](harness-usage/harness-usage-overview.md).

-   __Usage__

    ---

    - Look through the [Server REST API](server-api/rest-api/rest-api-overview.md),
      [Server Events WebSocket API](server-api/events-websockets-api/events-websocket-api-overview.md),
      [Remote Providers gRPC API](server-api/remote-providers-api/remote-providers-grpc-api-overview.md), or
      [`consortium.api` Python client](server-api/python-client/python-client-overview.md) to script automations
      and write custom clients.
    - Develop custom [listeners](framework-api/listeners/listeners-overview.md) and
      [agents](framework-api/agents/agents-overview.md) for the framework.

-   __Advanced__

    ---

    - Extend the framework further through writing
      [plugins](framework-api/plugins/plugins-overview.md)
      or [event hooks](framework-api/event-hooks/event-hooks-overview.md)
    - Look through the [API reference](reference/reference-overview.md) for full details on
      `consortium.api`, framework primitives, services, and exceptions.

</div>
