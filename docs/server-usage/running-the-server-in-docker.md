# Running the Server in Docker

On a [Docker install](../getting-started/installation.md#docker-install), Docker Compose
runs the server, a PostgreSQL 18 database (`postgres`) and a separate Docker engine that
builds agents (`dind`). The client runs in a container of its own: see
[Running the Client in Docker](../client-usage/running-the-client-in-docker.md).

## Managing the stack

```shell
docker compose up -d            # start the stack
docker compose ps               # show container and health status
docker compose logs -f server   # follow the server's log output
docker compose restart server   # restart the server
docker compose down             # stop the stack, leaving data/ intact
```

The server is ready once `docker compose ps` reports it as `healthy`.

[Reloading](server-usage-overview.md#command-line-options) with `-r` is not supported in
Docker. Restart the server instead.

## Where data is stored

| Data | Location |
|---|---|
| Configuration, repository files and logs | `data/` on the host |
| Extensions | `consortium/extensions/` on the host |
| Files the client uploads and downloads | `workspace/` on the host |
| Database | `postgres-data` volume |
| Image cache for agent builds | `builder-cache` volume |

`docker compose down` keeps all of these. `docker compose down -v` deletes both volumes,
**including the database**.

The database credentials default to `consortium` / `consortium`. To change them, set
[`POSTGRES_USER`, `POSTGRES_PASSWORD` and `POSTGRES_DB`](../getting-started/environment-variables.md#docker)
before the first start.

!!! warning "Sharing a checkout with a local install"
    Docker and local installs in the same checkout share the files under `data/`, but use
    separate databases by default. A file tracked in one database can appear
    [untracked](../cli-usage/managing-repositories.md#entries) in the other. Check which
    database you are using before you delete untracked files.

## Network access

The REST API and the Events WebSocket API are published on port 9999. This needs
`server.local_host` in `data/server/server_config.yaml` to stay `0.0.0.0`: with
`127.0.0.1`, the server is only reachable from inside its container.

## Listener ports

Docker publishes ports when a container starts, but listeners open theirs later. A listener
on a port that was not published is only reachable from inside the container.

Choose a range of ports for your listeners and publish it in `docker-compose.yml`:

```yaml title="docker-compose.yml"
    ports:
      - "9999:9999"
      - "8080-8090:8080-8090"
```

Then recreate the server with `docker compose up -d`.

## Adding extensions

Put the extension's directory anywhere under `consortium/extensions/` on the host, then
restart the server. It installs the dependencies that the extension declares as it starts.

```shell
docker compose restart server
```

Changes to an extension need only this restart too. Changes to the framework or server code
need a new image: `docker compose up -d --build server`.

## Building agents that compile in containers

Agent generators that compile in a container use the Docker engine in the `dind` service.
It needs no setup, and never uses the host's engine. The first build is slower because it
downloads its base image.

!!! warning
    The `dind` service runs privileged, which it needs to run a Docker engine. A privileged
    container is not fully isolated from the host. The `docker:dind-rootless` image narrows
    this, but has a slower storage driver and needs some extra setup.

To use another engine, such as a shared build server, change `DOCKER_HOST` for the server:

```yaml title="docker-compose.yml"
    environment:
      - DOCKER_HOST=tcp://builder.internal:2375
```

If you never build these agents, you can remove the `dind` service from
`docker-compose.yml`, along with the server's `DOCKER_HOST` entry and the `dind` entry under
its `depends_on`. Keep the `postgres` entry.
