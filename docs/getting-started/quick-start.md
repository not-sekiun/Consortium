# Quick Start

This guide gets a Consortium server and client running with their default configuration.
If you have not installed Consortium yet, follow the
[Installation](installation.md) guide first: the
[automatic install](installation.md#automatic-install-recommended) is recommended unless
you need [Docker containerization](installation.md#docker-install). For anything beyond
the defaults, follow the links to the relevant sections.

## Start the server

From the project root, start the server:

=== "Local install"

    ```shell
    uv run consortium.py server
    ```

=== "Docker install"

    ```shell
    docker compose up -d
    ```

    The server runs in the background. Check that it is ready with `docker compose ps`
    and follow its output with `docker compose logs -f server`.

This binds the server to the default socket address `0.0.0.0:9999`.

## Create the first account

A new persistent database has no user accounts. With the server running, create an
administrator in a separate terminal. The command prompts for a password:

=== "Local install"

    ```shell
    uv run consortium.py account create admin --role ADMIN
    ```

=== "Docker install"

    ```shell
    docker compose exec server python /consortium/consortium.py account create admin --role ADMIN
    ```

Then set the same password in `data/client/client_config.yaml`, which the client uses to log
in. See [User Accounts](../server-usage/user-accounts.md) for more.

!!! note
    You can skip this step if you used the [install script](installation.md#automatic-install-recommended)
    and accepted its account creation prompt (which already created `admin` and saved its
    password in `data/client/client_config.yaml`).

    Skip account creation for an in-memory database too. The server creates the
    [configured administrator](../server-usage/server-usage-overview.md#in-memory-database-account)
    at startup. The username and password both default to `admin`.

To change the bind address, user accounts, roles, or logging, see the
[Server Usage](../server-usage/server-usage-overview.md) section.

## Start the client

With the server running, start the client from the project root in a separate terminal:

=== "Local install"

    ```shell
    uv run consortium.py client
    ```

=== "Docker install"

    ```shell
    docker compose run --rm client
    ```

    `docker compose up` never starts the client: it needs an interactive terminal, which
    only `docker compose run` provides.

    !!! important
        A containerized client only sees the directories mounted into it. Downloads
        without `-o` and relative upload paths use `workspace/` on the host, and files
        written anywhere else in the container are lost when the client exits. See
        [Running the Client in Docker](../client-usage/running-the-client-in-docker.md).

The client reads `data/client/client_config.yaml` and connects to `127.0.0.1:9999` as
`admin` by default. Once connected, you land in the **Home** interpreter and can begin
operating against the server.

```plaintext
[+] Logged in to server at 127.0.0.1:9999 as 'admin'.
```

<div
  data-asciinema-cast="demos/first_login_demo.cast"
  data-poster="npt:4"
></div>

If the client cannot reach the server at startup, it opens in **disconnected mode**, where
you can connect manually with the `session connect` command. See
[Managing Client Sessions](../client-usage/client-sessions/managing-client-sessions.md).

To point the client at a different server or user account, see the
[Client Usage](../client-usage/client-usage-overview.md) section.

## Where to go next

- [Server Usage](../server-usage/server-usage-overview.md): configure the server's address, accounts, roles,
  and logging.
- [Client Usage](../client-usage/client-usage-overview.md): learn the interpreters, commands, and workflow
  for operating against a server.
