# Environment Variables

Consortium is configured in its [configuration files](../server-usage/server-configuration.md),
and command line flags override them for one run. Environment variables are used only where
neither works well. The configuration files cannot refer to them: `${NAME}` in a file is read
as plain text.

## Configuration

| Variable | Used by | Effect |
|----------|---------|--------|
| `CONSORTIUM_DATABASE_URL` | Server, and the `account`, `role` and `repo` commands | Overrides `server.database.url` in the server configuration. |

This is the only variable that overrides a setting. It lets the server and the commands use
the same database without a change to the file, which is how Docker Compose points both at
PostgreSQL. The server's `-db`/`--database` flag takes precedence over it, and an empty value
is ignored. See
[Configuration precedence](../server-usage/server-configuration.md#configuration-precedence).

!!! note
    While the variable is set, changing `server.database.url` in the file has no effect.

## Model providers

The [harness](../harness-usage/harness-usage-overview.md) leaves API keys to the provider's
own library, which reads them from the environment:

| Variable | Provider |
|----------|----------|
| `OPENAI_API_KEY` | `openai` |
| `ANTHROPIC_API_KEY` | `anthropic` |

The harness does not pass variables whose names look like secrets on to the agent's
[shell commands](../harness-usage/workspace.md).

## Docker

| Variable | Default | Effect |
|----------|---------|--------|
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` | `consortium` | Credentials and name of the Docker Compose database. Compose also builds the server's `CONSORTIUM_DATABASE_URL` from them. |
| `DOCKER_HOST` | `tcp://dind:2375` in Docker Compose | The Docker engine that agent generators build on. On a local install, the `docker` command reads it as usual. |
| `RUNNING_IN_DOCKER` | `1` in the image | Tells the server and client that they run in a container, for their warnings about ports and files. You do not need to set it. |

Set the `POSTGRES_*` variables in your shell or in a `.env` file beside `docker-compose.yml`.
Only Docker Compose reads that file: a local install does not. See
[Running the Server in Docker](../server-usage/running-the-server-in-docker.md).

## Install scripts

| Variable | Effect |
|----------|--------|
| `CONSORTIUM_REPO_URL` | Clone from this Git URL, such as your own fork. |
| `CONSORTIUM_BRANCH` | Clone this branch or tag. |
| `PGPASSWORD` | Windows only: password of the PostgreSQL `postgres` superuser, for `-WithPostgres`. |

Everything else is a flag. See [`install.sh`](../scripts/install-sh.md#options) and
[`install.ps1`](../scripts/install-ps1.md#options).

## Terminal output

| Variable | Used by | Effect |
|----------|---------|--------|
| `NO_COLOR` | Everything | Any value except an empty one turns color off, as described at [no-color.org](https://no-color.org). |
| `FORCE_COLOR` | Everything | Keeps color on when the output is not a terminal. |
| `PROMPT_TOOLKIT_COLOR_DEPTH` | Prompts and menus | Sets the color depth, such as `DEPTH_8_BIT`. |
| `TERM` | CLI commands and harness | `dumb` turns off the interactive menus, and gives the harness a plain line prompt. |

The server, client and harness follow `NO_COLOR` and `FORCE_COLOR` while their
[`terminal.color` setting](../server-usage/server-configuration.md#terminal-section) is
`auto`. `always` and `never` go before both variables.
