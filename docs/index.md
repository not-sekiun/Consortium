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

Consortium is a collaborative command and control (C2) framework for adversarial
simulation. Its server, interactive client and extension framework support multiple
programming languages and network protocols.

!!! warning "Alpha software"
    Breaking changes can occur at any time. There is no supported upgrade or migration
    path. Be prepared to discard local state and rebuild from a clean installation.

<div class="grid cards" markdown>

-   __Get started__

    ---

    - [Choose an installation method](getting-started/installation.md)
    - [Start the server and client](getting-started/quick-start.md)
    - [Run the client in Docker](client-usage/running-the-client-in-docker.md)

-   __Configure the server__

    ---

    - [Settings and precedence](server-usage/server-configuration.md#configuration-precedence)
    - [HTTPS and client trust](server-usage/server-configuration.md#https)
    - [Logging and redaction](server-usage/logging.md)

-   __Manage access__

    ---

    - [Create the first account](server-usage/user-accounts.md#creating-the-first-account)
    - [Roles and permissions](server-usage/roles-and-permissions.md)
    - [Check which sessions a change revokes](server-usage/user-accounts.md#session-revocation)

-   __Choose an interface__

    ---

    - [Interactive client](client-usage/client-usage-overview.md)
    - [Local management CLI](cli-usage/cli-usage-overview.md)
    - [Experimental harness](harness-usage/harness-usage-overview.md)

-   __Use the server API__

    ---

    - [REST API](server-api/rest-api/introduction.md)
    - [Events WebSocket API](server-api/events-websockets-api/introduction.md)
    - [Python client guide](server-api/python-client.md) and [reference](reference/api/python-client-overview.md)

-   __Read the framework docs__

    ---

    - [Extension types and project structure](framework-api/framework-api-overview.md)
    - [Runnable lifecycle](framework-api/runnable-lifecycle.md)
    - [API reference](reference/reference-overview.md)

</div>

[Report a documentation issue on GitHub](https://github.com/not-sekiun/Consortium/issues)
