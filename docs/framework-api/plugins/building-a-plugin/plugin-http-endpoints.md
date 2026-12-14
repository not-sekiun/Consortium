# Serving HTTP from a Plugin

A plugin can serve HTTP on the Consortium server's own socket address, next to the REST
API. It does this through `self.app_service`, which offers two ways to register endpoints:

| Method                                      | Registers                                                                                   |
|---------------------------------------------|---------------------------------------------------------------------------------------------|
| `include_router(router, *, prefix)`         | A FastAPI `APIRouter`, with every route placed under `prefix`.                              |
| `mount(path, app, *, auth, lifespan)`       | Any ASGI application under `path`: FastAPI, Starlette, `StaticFiles`, an MCP server, etc.  |

Every registration is attributed to the plugin that made it.

## Register in `on_setup()`

Register endpoints in `on_setup()`, which runs once when the server loads the plugin at
startup. Once every startup plugin is loaded, the server freezes its routes and starts
serving. From then on the routes cannot change, and any further `include_router()` or
`mount()` call raises `AppConfigurationFrozenError`.

This means:

- Only plugins loaded at server startup can serve HTTP. A plugin loaded into a running
  server cannot add routes.
- Do not register in `on_started()`: it runs every time the plugin starts, not only once.

```python
from fastapi import APIRouter

from consortium.framework.plugins import BasePlugin


class Plugin(BasePlugin):
    label = "consortium.plugins.status_page"
    name = "Status Page Plugin"
    description = "Serves a small status endpoint."
    version = "0.1.0"
    compatible_framework_version = ">=0.1.0a1"
    authors = {"Your Name"}
    autostart = True

    async def on_setup(self) -> None:
        router = APIRouter()

        @router.get("/status")
        async def status() -> dict[str, str]:
            return {"plugin": self.name, "state": self.status.state.value}

        # Served at GET /status-page/status
        self.app_service.include_router(router, prefix="/status-page")

    async def on_running(self) -> None:
        await self.stop_event.wait()
```

## Choosing a path

A prefix or mount path must be an absolute, literal path such as `/status-page`: it starts
with `/`, and has no query string, path parameters, `//`, `.` or `..` segments. A trailing
`/` is dropped.

These namespaces are reserved for the framework, along with everything under them:
`/` itself, `/api`, `/docs`, `/redoc` and `/openapi.json`. Using one raises
`AppInvalidPathError`.

A plugin's namespace cannot overlap another plugin's. For example, `/tools` and
`/tools/extra` cannot belong to two different plugins. Duplicate routes (the same method and
path), duplicate mounts and duplicate OpenAPI operation IDs are refused too. All of these
raise `AppRegistrationConflictError`. Give each route a distinct function name, or an
explicit `operation_id`, so the operation IDs stay unique.

## Authentication

Routes added with `include_router()` always require a logged-in Consortium user, exactly like
the REST API.

A mount chooses its policy with `auth`:

| `auth`          | Behaviour                                                                                          |
|-----------------|----------------------------------------------------------------------------------------------------|
| `"required"`    | The default. Requests need a valid Consortium session, as for the REST API.                        |
| `"public"`      | Consortium authentication is skipped. Anyone who can reach the server can call the mount.          |
| `"application"` | Consortium authentication is skipped and the mounted application authenticates requests itself.   |

The server's remote host allow and deny lists apply to every plugin endpoint, whatever the
policy.

!!! warning
    `"public"` exposes the mount to every client that can reach the server. Use it only for
    content that is safe for anyone to read.

## Mounting an ASGI application

```python
from fastapi.staticfiles import StaticFiles


class Plugin(BasePlugin):
    ...

    async def on_setup(self) -> None:
        self.app_service.mount(
            "/status-page/assets",
            StaticFiles(directory=self.root_directory / "static"),
            auth="required",
        )
```

Some ASGI applications need their lifespan run to work, for example to start a session
manager. Mounted applications' own lifespans are not run automatically. Pass the lifespan
explicitly as `lifespan`: the server enters it when HTTP starts, and exits mounts' lifespans
in reverse order on shutdown. The bundled `consortium_mcp` plugin does this to serve MCP at
`/mcp`:

```python
async def on_setup(self) -> None:
    app = _DeferredMCPApp(app_service=self.app_service)
    self.app_service.mount(path="/mcp", app=app, auth="required", lifespan=app.lifespan)
```

## Endpoints and the plugin lifecycle

Endpoints stay registered for as long as the server runs, but they only answer while their
plugin is running. While the owning plugin is not in the `RUNNING` state, for example before
it is started or after it is stopped, its endpoints respond `503 Service Unavailable`. A
plugin with `autostart = False` therefore registers its endpoints at startup, and they start
answering once the plugin is started.

Starting, stopping and restarting such a plugin work as usual. Unloading or reloading it
does not: the routes cannot be removed from a running server, so those requests raise
`PluginRequiresServerRestartError`. Restart the server to unload or reload a plugin that
serves HTTP.
