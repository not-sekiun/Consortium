# Serving HTTP from a Plugin

A plugin can serve HTTP on the Consortium server's own socket address, next to the REST
API. It does this through `self.services.extension_app_service`, which offers two ways to
register endpoints:

| Method                                      | Registers                                                                                   |
|---------------------------------------------|---------------------------------------------------------------------------------------------|
| `include_router(router, *, prefix)`         | A FastAPI `APIRouter`, with every route placed under `prefix`.                              |
| `mount(path, app, *, auth, lifespan)`       | Any ASGI application under `path`: FastAPI, Starlette, `StaticFiles`, an MCP server, etc.  |

Every registration is attributed to the extension that made it, by its label. Other kinds of
extension have the same service: see [Other extensions](#other-extensions).

### `include_router()` vs. `mount()` and OpenAPI

- `include_router()` includes its routes in the server's `/openapi.json` and `/docs`, which
  also exposes them to OpenAPI schema consumers such as `consortium_mcp`.
- `mount()` isolates the child ASGI application from the server's OpenAPI schema. Prefer
  `mount()` for static assets, standalone ASGI servers, or a Web UI's internal API that
  should not appear in the framework's REST API schema.

## Register in `on_setup()`

Register endpoints in `on_setup()`, which runs once when the server loads the plugin at
startup. Once every startup plugin is loaded, the server freezes its routes and starts
serving. From then on the routes cannot change, and any further `include_router()` or
`mount()` call raises `AppConfigurationFrozenError`.

This means:

- Only extensions loaded at server startup can serve HTTP. A plugin loaded into a running
  server cannot add routes.
- Add every route to a router before you register it. If a route added later conflicts with
  another extension's, everything under that router's prefix responds
  `503 Service Unavailable`.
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
        self.services.extension_app_service.include_router(
            router, prefix="/status-page"
        )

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

A plugin's namespace cannot overlap another extension's. For example, `/tools` and
`/tools/extra` cannot belong to two different extensions. The same path cannot be registered
twice, even by one extension: combine the routers into one instead. Duplicate OpenAPI
operation IDs are refused too. All of these raise `AppRegistrationConflictError`. Give each
route a distinct function name, or an explicit `operation_id`, so the operation IDs stay
unique.

### Nested paths

A single plugin may register nested paths under its own namespace, for example
`/my-plugin/api` alongside `/my-plugin`. A request goes to the **longest registered path**
that contains its own, and gets the `auth` policy of that registration. The order of
registration does not matter:

```python
async def on_setup(self) -> None:
    self.services.extension_app_service.mount(
        "/my-plugin",
        StaticFiles(directory=self.root_directory / "static", html=True),
        auth="public",
    )
    # Answers everything under `/my-plugin/api`, and requires a login.
    self.services.extension_app_service.mount(
        "/my-plugin/api", api_app, auth="required"
    )
```

The longest path answers every request under it. If it has no matching route the response is
`404 Not Found`: the request is not passed on to a shorter path.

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

### WebSockets

A WebSocket endpoint follows the same rules as an HTTP one. Where a login is required (every
`include_router()` route, and mounts with `auth="required"`), the client presents a
single-use ticket from `POST /api/ws/ticket` in the `ticket` query parameter, exactly as for
the [events WebSocket](../../../server-api/events-websockets-api/authentication.md). A
refused connection is closed before it is accepted, which clients see as an HTTP `403`
response to the handshake.

!!! warning
    `"public"` exposes the mount to every client that can reach the server. Use it only for
    content that is safe for anyone to read.

### Resolving users and checking permissions with `self.services.extension_app_service.auth`

`self.services.extension_app_service.auth` provides Consortium JWT authentication and RBAC helpers
that work on both `include_router()` routes and mounted FastAPI sub-applications. Mounted
child apps do not need to import internal JWT configuration. `request.app` is never the
server's own application, so it does not give access to the server's services.

| Helper                                         | Behaviour                                                                                                  |
|------------------------------------------------|------------------------------------------------------------------------------------------------------------|
| `auth.get_current_user`                        | FastAPI dependency returning the authenticated user (`UserProtocol`), or raising HTTP `401`.               |
| `auth.requires(permission)`                    | FastAPI dependency enforcing a `UserPermissions` value, raising HTTP `401` or `403`.                       |
| `auth.has_permission(user, permission)`        | Returns `True` if `user`'s role grants `permission`, otherwise `False`.                                    |
| `auth.require_permission(user, permission)`    | Raises HTTP `403` if `user`'s role does not grant `permission`.                                            |

```python
from typing import Annotated

from fastapi import Depends, FastAPI

from consortium.api.models.enums import UserPermissions
from consortium.framework.objects import UserProtocol
from consortium.framework.services import ExtensionHttpAuthProtocol


def build_api_app(auth: ExtensionHttpAuthProtocol) -> FastAPI:
    api = FastAPI()

    @api.get("/me")
    async def current_user(
        user: Annotated[UserProtocol, Depends(auth.get_current_user)],
    ) -> dict[str, object]:
        return {
            "username": user.username,
            "can_read_users": auth.has_permission(
                user=user, permission=UserPermissions.READ_ALL_USERS
            ),
        }

    @api.get(
        "/users",
        dependencies=[auth.requires(UserPermissions.READ_ALL_USERS)],
    )
    async def list_users() -> dict[str, str]:
        return {"status": "authorized"}

    return api
```

For conditional checks inside a route handler, call `auth.require_permission(user, permission)`
directly after resolving `user` with `Depends(auth.get_current_user)`.

## Mounting an ASGI application

```python
from fastapi.staticfiles import StaticFiles


class Plugin(BasePlugin):
    ...

    async def on_setup(self) -> None:
        self.services.extension_app_service.mount(
            "/status-page/assets",
            StaticFiles(directory=self.root_directory / "static"),
            auth="required",
        )
```

Some ASGI applications need their lifespan run to work, for example to start a session
manager. Mounted applications' own lifespans are not run automatically. Pass the lifespan
explicitly as `lifespan`: the server enters it when HTTP starts, and exits mounts' lifespans
in reverse order on shutdown. State that it yields is available as `request.state`. If a
lifespan raises, or takes more than 60 seconds to start, the error is logged and only that
mount stops answering: its requests get `503 Service Unavailable`. The bundled
`consortium_mcp` plugin does this to serve MCP at
`/mcp`:

```python
async def on_setup(self) -> None:
    app = _DeferredMCPApp(app_service=self.services.extension_app_service)
    self.services.extension_app_service.mount(
        path="/mcp", app=app, auth="required", lifespan=app.lifespan
    )
```

## Calling the server's API

An extension can use the server's REST API, and the endpoints of other extensions, without
going through the network. `self.services.extension_app_service` has two methods for it:

| Method | Gives you |
|---|---|
| `get_openapi_schema()` | The API's OpenAPI schema, as served at `/openapi.json`. |
| `call_api(scope, receive, send)` | An ASGI application that handles a request as if it came from the network. |

Give `call_api` to an ASGI client:

```python
import httpx2


async def list_listeners(self, authorization: str) -> list[dict]:
    transport = httpx2.ASGITransport(app=self.services.extension_app_service.call_api)
    async with httpx2.AsyncClient(
        transport=transport, base_url="http://consortium"
    ) as client:
        response = await client.get(
            "/api/listeners/all", headers={"Authorization": authorization}
        )
        response.raise_for_status()
        return response.json()
```

The request needs a logged-in user's `Authorization` header, like any other. An ASGI client
usually reports `127.0.0.1` as its address. If you forward a request for someone else, set
`scope["client"]` to their address so that the remote host lists apply to them.

The schema is complete once every startup extension has loaded. Read it in a mount's
`lifespan` or later, not in `on_setup()`.

To work with the server directly rather than through its API, use the other services on
`self.services`.

## Endpoints and the plugin lifecycle

Endpoints stay registered for as long as the server runs, but they only answer while their
plugin is running. While the owning plugin is not in the `RUNNING` state, for example before
it is started or after it is stopped, its endpoints respond `503 Service Unavailable` and
refuse new WebSocket connections. A
plugin with `autostart = False` therefore registers its endpoints at startup, and they start
answering once the plugin is started.

Starting, stopping and restarting such a plugin work as usual. Unloading or reloading it
does not: the routes cannot be removed from a running server, so those requests raise
`ExtensionRequiresServerRestartError`. Restart the server to unload or reload a plugin that
serves HTTP.

When the server shuts down, requests and WebSockets that are still open, such as a streaming
response, have 5 seconds to finish and are then cancelled.

## Other extensions

Every extension has `self.services.extension_app_service`. What differs is where it can
register endpoints before the routes are frozen, and when they answer:

| Extension | Register in | Endpoints answer |
|---|---|---|
| Plugin | `on_setup()` | While the plugin is running |
| Event hook | `on_setup()` | While the hook is loaded |
| Listener or agent profile | The template's `__init__()` | While the profile is loaded |
| Agent handler | The handler's `__init__()` | While the handler is loaded |

Listeners, agent generators, build steps and agent capabilities created while the server
runs have the service too, but registering from them raises `AppConfigurationFrozenError`.

An extension of any kind that registered endpoints cannot be unloaded or reloaded without a
server restart.

If an extension fails to load, because its `__init__()` or `on_setup()` raises or its
endpoints cannot be registered, the error is logged, the extension is skipped and its
endpoints are removed. The server still starts. A plugin that loads but fails to start keeps
its endpoints, which respond `503 Service Unavailable` until it is running.
