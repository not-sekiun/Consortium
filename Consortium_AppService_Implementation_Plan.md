# Consortium AppService Implementation Plan

Introduce an AppService that owns Consortium's FastAPI application and HTTP runtime. Give plugins a small set of registration helpers with sensible defaults, plus a direct `get_app()` escape hatch. The service should support ordinary API extensions, mounted applications, static web interfaces, and MCP without reproducing FastAPI's API.

Project: `C:\Users\angus\Desktop\Consortium`
Date: 7 October 2026
Status: Proposed implementation based on the codebase audit

This plan supersedes the separate-port recommendation in `Consortium MCP Plugin Implementation Plan.md` for the intended integrated architecture. The earlier plan remains useful for MCP-specific adapter and authentication concerns.

## Scope and design decisions

AppService will own application construction, built-in HTTP configuration, plugin registrations, mounted application lifespans, OpenAPI customization, and Uvicorn execution. Server will retain responsibility for starting and stopping Consortium services and components.

Keep the plugin-facing surface to three methods: `get_app()`, `include_router()`, and `mount()`. Plugins continue to use native `APIRouter`, `FastAPI`, `StaticFiles`, middleware classes, dependencies, and ASGI applications. Runtime orchestration methods used by Server are separate from this extension interface.

Freeze supported HTTP configuration before serving. For the initial version, starting, stopping, unloading, or reloading an HTTP-contributing plugin during a server run requires a server restart. Ordinary background plugins retain their existing lifecycle behavior. This avoids introducing a general system for replacing middleware, draining individual mounts, removing routes, or reversing arbitrary application mutations.

The raw app is an intentional escape hatch. Mutations through it are trusted plugin code and can bypass helper checks. Do not create a proxy app, monkey-patch FastAPI methods, reconstruct arbitrary route matching, or promise that the service can undo every direct mutation.

## Audit findings that drive the implementation

Paths below are relative to the project root.

| Finding | Evidence | Required response |
| --- | --- | --- |
| Server currently owns application construction, routers, middleware, exception handlers, schema edits, and Uvicorn. | `consortium/server/server.py`, especially application construction at line 66 and runtime at line 299. | Extract HTTP ownership into AppService while retaining component orchestration in Server. |
| Plugins start inside the application's lifespan. | `server.py` lines 138 and 292. | Prepare plugins before Uvicorn first invokes the ASGI application. |
| Starlette builds its middleware stack before entering lifespan. | Installed Starlette source and an isolated runtime probe. | Middleware configuration must finish before the first ASGI invocation. |
| Mounted application lifespans do not run automatically. Routers included after lifespan entry also miss their lifespan initialization. | Isolated probes and FastAPI documentation. | Register routers before startup and explicitly manage mounted lifespans. |
| Almost every HTTP path requires a Consortium bearer token. | `server_middleware.py` line 51. | Add explicit authentication policy for managed mounts so static entry pages and applications with their own authentication can work. |
| Authentication and permissions are separate. | Authentication middleware and `AuthorizeUserRequest` in `server_dependencies.py`. | Preserve endpoint permission checks; mount authentication alone does not grant operation permissions. |
| The custom HTTP exception handler supports only selected status codes. | `server_exception_handlers.py` lines 43 through 68. | Preserve existing custom responses while allowing ordinary HTTP exceptions such as status 400 to retain their intended status. |
| OpenAPI corrections mutate a cached schema once during construction. | `server.py` lines 119 and 123. | Reapply corrections on schema generation. |
| The installed FastAPI regenerates OpenAPI when registered routes change, discarding previous manual edits. | FastAPI 0.141.1 source and an isolated probe. | Do not rely on one-time schema mutation or assume stale-cache behavior from older versions. |
| Route order can shadow a later route. | A probe of `/items/{item_id}` followed by `/items/special`. | Use exclusive extension namespaces and modest collision checks; leave matching within a plugin's router to FastAPI. |
| Plugin unload does not track HTTP contributions. Some unload paths return early when a plugin is no longer running. | `component_registry_services/plugin_registry_service.py`. | Check HTTP ownership before state-based early returns and before any destructive lifecycle action. |
| Existing API fixtures call server startup directly. | `tests/api_tests/conftest.py` lines 136 through 151; equivalent fuzz fixtures. | Exercise real ASGI lifespan as well as framework preparation. |
| Services are injected into component classes during subclass initialization. | `BasePlugin.__init_subclass__` and `construct_services_dataclass`. | Create a stable AppService singleton before component imports and expose it through Services. |

The audit probes used FastAPI 0.141.1, Starlette 1.4.1, and Uvicorn 0.52.1 from the project's environment. Dependency lower bounds are broader, so implementation must either work across the supported range or update those bounds deliberately.

## Ownership and module boundaries

Create `consortium/server/services/app_service.py`. Its responsibilities are:

- Construct a fresh FastAPI application for a server run.
- Install built-in routes, standard middleware, exception handlers, and repeatable OpenAPI customization.
- Register plugin routers and mounts, recording ownership and mount policy.
- Enter and exit explicitly registered application lifespans.
- Configure and run Uvicorn using existing host, port, TLS, logging, and server-header settings.
- Expose the current real FastAPI application through `get_app()`.

Keep Server responsible for path preflight, loading configuration-backed services and profiles, plugin orchestration, framework events, and framework shutdown. AppService must not independently start another set of domain services or replace the existing singleton graph.

Add AppService to `server_singletons.py`, the `Services` dataclass, and `construct_services_dataclass()`. Instantiate the service early enough that component classes receive the same service object. Build or configure the HTTP application after the singleton module has finished initializing.

Avoid importing built-in API modules at the top of AppService's module. Those modules already access server singletons. Defer those imports to the application configuration step to avoid a circular import through a partially initialized singleton module.

Use a fresh app when preparing another server run or an isolated test. Do not accumulate middleware, routes, or closed lifespan contexts across runs, and do not replace the service singleton behind already-injected component references.

## Minimal extension interface

The intended interface is illustrative; final type aliases should use the installed FastAPI and Starlette types.

```python
def get_app(self) -> FastAPI: ...


def include_router(
    self,
    router: APIRouter,
    *,
    owner: str,
    prefix: str,
) -> None: ...


def mount(
    self,
    path: str,
    app: ASGIApp,
    *,
    owner: str,
    auth: Literal["required", "public", "application"] = "required",
    lifespan: Lifespan | None = None,
) -> None: ...
```

Use the plugin instance ID as the ownership key and retain its label for readable diagnostics. Prefixes remain explicit; `/plugins/<label>` is the recommended convention. Keep registration records internal rather than exposing another generic registry API.

`include_router()` accepts a normal, already-configured APIRouter. Endpoint descriptions, response models, tags, dependencies, and handlers remain native router declarations. Built-in route installation can use a private trusted path so that plugin helpers do not need override flags for reserved framework namespaces.

`mount()` accepts native ASGI applications, including StaticFiles. An explicitly supplied lifespan callable is entered with the mounted application as its argument. Do not guess which arbitrary ASGI object has startup behavior. APIRouter lifespans are handled by FastAPI when the router is included before startup; do not also register those lifespans manually.

`get_app()` returns the actual application for inspection, native middleware configuration, advanced integrations, and other unsupported helper options. It raises a clear error if the server has not prepared an application yet. Reading the app after startup remains valid; direct structural mutation after startup is outside the supported contract.

Do not add service versions of `get`, `post`, `websocket`, `add_exception_handler`, dependency overrides, CORS configuration, or static-file configuration. Native APIs already cover these cases.

## Registration defaults and guards

Implement checks before changing the application wherever practical:

1. Require an absolute, nonempty path or prefix. Treat path segments correctly when testing overlap; `/ui` must not match `/uikit`.
2. Reserve framework namespaces, including `/api`, `/docs`, `/redoc`, and `/openapi.json`. Reject root catch-all mounts through the helper. Advanced root hosting remains available through `get_app()`.
3. Reject overlapping mount ownership and plugin prefixes that would capture another owner's paths. Allow an owner to build its own internal routing structure with native FastAPI tools.
4. Reject duplicate method-and-path registrations and duplicate operation IDs. Include both owners in errors. Do not attempt complete equivalence analysis of arbitrary regexes or path converters.
5. Reject registration after configuration has frozen, with an actionable restart-required error.
6. Record ownership and policy only after successful registration. If registration can partially mutate the app before failing, fail application preparation rather than silently serving that partial state.

Use a small error taxonomy in the existing service-exception style: configuration unavailable or frozen, registration conflict, and lifecycle failure. Avoid a separate exception for every FastAPI option.

Raw application access can defeat these checks. A final structural validation pass may catch obvious duplicates introduced directly, but it is not a sandbox or a general rollback mechanism.

## Startup and shutdown sequence

Refactor the current ordering so plugin startup runs before Uvicorn invokes the app:

```text
Load server and logging configuration
    -> prepare AppService and built-in HTTP configuration
    -> run framework preflight and initialize services
    -> discover and start enabled autostart plugins
       -> on_started registers HTTP contributions
    -> validate and freeze application configuration
    -> run Uvicorn
       -> enter application and mounted lifespans
       -> bind listener and report readiness
       -> serve requests
       -> stop accepting and drain requests
       -> exit application lifespans
    -> stop framework components and finish cleanup
```

Reuse `on_started()` for plugin configuration. Do not introduce another generic plugin hook solely to work around the current ordering. Plugins must perform structural registration before that hook returns; `on_running()` is not a reliable configuration phase.

Separate the existing `_lifespan` responsibilities to avoid starting the framework twice. Server should own the outer preparation and teardown scope; AppService's ASGI lifespan should own HTTP resource contexts. Wrap preparation and runtime in cleanup that also handles partial startup, failed binds, and cancellation.

Track enough readiness state to distinguish preparing the framework from accepting HTTP requests. Update or extend ServerStatus only as needed. Review START_SERVER event timing and documentation when changing readiness behavior; coroutine creation or entry into lifespan is not proof that the socket is bound.

Keep the existing configuration values when moving Uvicorn construction. Hold the Uvicorn server instance so internal shutdown can request its normal graceful exit. Avoid a second event loop, nested `asyncio.run()`, or additional signal ownership inside a plugin. Treat bind failure as a failed startup even if an earlier socket availability check passed.

Enter and exit mounted lifespan contexts in the same ASGI lifespan task. Use an AsyncExitStack or equivalent standard context composition, enter in registration order, and exit in reverse order. Recreate contexts on a new run. If a later startup fails, unwind already-entered contexts and continue framework cleanup.

Keep HTTP resources in these lifespans rather than entering an AnyIO context in a plugin start task and exiting it from a different stop task. Plugin start can run under `asyncio.wait_for`, so task identity is not guaranteed across hooks.

The component lifecycle calls `on_stopped()` before setting `stop_event`. Preserve that contract and ensure no new shutdown path waits for that event inside the hook. Apply bounded cleanup where owned network tasks could otherwise hang.

## Authentication and response behavior

Retain Consortium authentication as the default for ordinary plugin routes and managed mounts. Authentication confirms identity; endpoint dependencies continue to enforce operation permissions.

Extend the existing HTTP authentication middleware to consult AppService's registered mount policy:

- `required`: apply Consortium's normal HTTP authentication.
- `public`: allow requests to this mount without Consortium credentials, suitable for a static login page and its assets.
- `application`: delegate authentication for this mount to the mounted application, suitable for MCP or another app with its own authentication protocol.

Both nondefault modes require explicit registration. An unknown path or a mount added directly through `get_app()` retains the normal authentication behavior unless the plugin explicitly implements something else. Do not turn the policy into a loosely matched list of string prefixes.

Public static assets do not make the REST API public. A web UI authenticates its API requests through the existing login and bearer-token flow. Keep host restrictions and shutdown checks independent of mount authentication choices.

The current authentication middleware is HTTP middleware. It must not be described as automatically protecting WebSocket handlers. Preserve explicit ticket-based authentication on existing WebSockets, and document that new WebSocket routes and mounted apps must implement their own appropriate WebSocket authentication.

Preserve existing Consortium error responses and login special cases. Add a conventional fallback for HTTPException statuses outside the current custom mapping, retaining status and headers. Keep mounted applications' response formats and authentication challenges intact. Verify that shared logging and middleware do not buffer or corrupt streaming MCP responses.

## OpenAPI behavior

Move schema corrections out of one-time constructor edits and into a repeatable customization function used whenever the app produces a new schema. Keep the function idempotent and preserve the existing login and error-model corrections.

The installed FastAPI tracks route versions. Do not access its private version counter from Consortium. Use supported customization and cache invalidation behavior, and test against the declared dependency range.

Preserve clean operation IDs generated from route names. Reject duplicate IDs during final validation. Plugins should supply stable, descriptive names instead of relying on common handler names such as `get_status` across every extension.

Routers included in the parent contribute to its OpenAPI schema. Mounted applications own their own schemas and do not automatically merge into the parent document. Static mounts need no schema merging. Document this distinction rather than building an OpenAPI aggregation subsystem.

## Plugin lifetime and failure handling

Track plugins that contribute through the helpers. Because `get_app()` cannot reveal who mutates the returned object, add one explicit plugin metadata flag, such as `modifies_http_app = False`, for plugins that use the raw escape hatch to change the app. Require direct-mutating plugins to set it to true. Helper registrations also establish participation automatically.

This flag is a declaration, not enforcement against arbitrary Python code. It closes the lifecycle ownership gap without diffing the entire FastAPI object or intercepting its methods.

Check HTTP participation before hot start, stop, cancel, restart, unload, and reload operations. In particular, place unload guards before the existing early return for plugins that are not RUNNING. A force-unload option must not leave HTTP handlers pointing at removed resources; require restart for HTTP contributors even when force is requested.

Permit normal component teardown during whole-server shutdown after HTTP traffic has drained. Keep the exception for this controlled shutdown internal to the framework rather than exposing a general bypass flag to plugins.

If an HTTP plugin fails while preparing its contribution, abort the application startup and unwind resources. Existing plugin loading often logs errors and continues; preserve that behavior for unrelated background plugins, but do not silently serve a partially modified app. Rebuild from a fresh app on the next attempt.

If an HTTP owner later fails and its handlers depend on that plugin's runtime, surface the failure and initiate coordinated server shutdown. Do not pretend its contribution can always be safely removed in place. Document that application resource lifespans are the preferred owner of resources used by HTTP handlers.

## Common extension recipes

**Additional API endpoints:** construct an APIRouter with native models and permission dependencies, then call `include_router()` in `on_started()`. The plugin's running hook can wait on `stop_event` when it has no other background work.

**Static web interface:** construct `StaticFiles(directory=..., html=True)` and mount it at an explicit path such as `/ui`, with `auth="public"` when the browser must load the login interface. Resolve and validate the directory using normal StaticFiles behavior. HTML mode does not automatically provide arbitrary single-page-application route fallback; that remains application-specific.

**Middleware:** configure native middleware through `get_app()` before serving, declaring raw application participation. Prefer middleware on a plugin's own sub-application when it should affect only that application. Global middleware ordering follows native FastAPI rules and is documented and tested; do not invent priority sorting.

**MCP:** obtain the finalized parent app for conversion, mount the MCP ASGI application, and explicitly register its lifespan. Preserve caller identity and REST permissions when adapting API operations. Access to the app does not automatically authenticate MCP calls or forward credentials.

MCP catalog creation must happen after other route contributions are complete. A small MCP-specific deferred ASGI application can reserve the mount during `on_started()` and construct FastMCP from the finalized app during its registered lifespan. That wrapper belongs in the MCP plugin, not in AppService. It keeps MCP ordering concerns out of the generic service and avoids fetching the server's schema over HTTP before its socket exists.

## File changes

| File or area | Planned change |
| --- | --- |
| `consortium/server/services/app_service.py` | Add application ownership, registration helpers, lifecycle composition, and HTTP runtime. |
| `consortium/server/exceptions/service_exceptions/app_service_exceptions.py` | Add a small set of actionable service errors. |
| `consortium/server/server.py` | Delegate HTTP setup/runtime and move framework preparation before ASGI startup. |
| `consortium/server/server_singletons.py` | Create the stable AppService instance in a safe order. |
| `consortium/server/utils.py` | Add AppService to Services injection; retain existing operation-ID conventions. |
| `consortium/server/server_middleware.py` | Apply managed mount authentication policy while preserving default behavior. |
| `consortium/server/server_exception_handlers.py` | Preserve supported custom errors and add a standard fallback for other HTTP statuses. |
| `consortium/server/objects/server_objects.py` | Adjust readiness state if needed by the runtime transition. |
| `consortium/framework/plugins/base_plugin.py` | Add the explicit raw-app participation declaration and document HTTP plugin lifecycle. |
| `plugins_service.py` and `component_registry_services/plugin_registry_service.py` | Enforce restart requirements across management paths and distinguish HTTP setup failures. |
| API and fuzz fixtures | Run framework preparation and real application lifespan, then unwind both. |
| Framework service and plugin documentation | Document the three helpers, raw escape hatch, authentication choices, and restart policy. |

Only split further modules out of AppService when they contain a substantial independent responsibility. Do not create a new framework package for each helper or each integration type.

## Implementation stages

1. **Extract HTTP ownership.** Move app construction and Uvicorn setup into AppService, inject it into Services, and update existing app access in tests. Preserve current REST paths and response contracts.
2. **Correct startup and lifespan ordering.** Prepare plugins before the first ASGI invocation, compose mounted resource lifespans, handle partial failures, and establish the configuration freeze.
3. **Add the two registration helpers.** Implement ownership, namespaces, modest conflict checks, mount authentication policy, and explicit lifespan registration.
4. **Integrate lifecycle restrictions.** Add raw-app participation metadata, enforce restart requirements across plugin management, and ensure HTTP setup failures cannot leave a partially configured running server.
5. **Make schema and errors extensible.** Apply OpenAPI corrections on regeneration and retain valid plugin HTTPException statuses.
6. **Verify representative integrations.** Exercise one simple router, one static mount, one middleware extension, and one mounted application with a real lifespan. Add the MCP plugin only after this service contract is working.
7. **Document and migrate the MCP plan.** Provide copyable examples and replace the separate-port default with the shared app approach. Keep separate hosting as an optional deployment choice.

## Verification and acceptance

Use isolated tests that exercise observable behavior rather than reproducing the implementation's internal data structures.

| Area | Required cases |
| --- | --- |
| Existing API | Login, role permissions, custom errors, docs access, repository endpoints, and WebSocket ticket behavior retain their contracts. |
| Startup timing | A plugin can add native middleware before startup; the same supported registration attempted after freeze reports restart required. |
| Mounted resources | Startup happens once, cleanup once in reverse order, and partial startup failure unwinds earlier contexts. |
| Real lifespan | Fixtures enter ASGI lifespan; a router with a lifespan and an explicitly managed mounted app both initialize. |
| Registration | Reserved paths, mount overlap, duplicate method/path pairs, and duplicate operation IDs are rejected without silent replacement. |
| Authentication | Protected routes reject missing credentials; public UI assets load; API permissions remain enforced; an application-authenticated mount can serve its own authentication flow. |
| Middleware and errors | Native middleware order is predictable; HTTPException(400) retains 400; existing login error behavior remains; mounted response headers are preserved. |
| OpenAPI | Added routes appear, schema corrections survive regeneration, and mounted schemas remain independent. |
| Plugin management | HTTP owners cannot be hot-unloaded or restarted, including force paths and non-RUNNING owners; ordinary background plugin lifecycle still works. |
| Runtime failures | Failed binds, startup cancellation, and failed plugin preparation clean up resources and do not report false readiness. |
| Streaming and cleanup | A streaming mounted endpoint survives normal use and disconnect; graceful shutdown releases resources without hanging. |
| Repeated use | A fresh server preparation does not inherit routes, middleware, or closed contexts from the previous run. |

Run focused new service tests, the relevant plugin lifecycle tests, and existing API regression tests using their isolated repositories. Add a small real-runtime test for readiness and shutdown where an in-memory transport cannot reproduce Uvicorn ordering. Keep tests away from normal server data and do not launch bundled operational components merely to test HTTP extension support.

The implementation is complete when all four extension cases work through native FastAPI objects, the shared server preserves existing behavior, errors clearly identify unsupported late changes, and AppService remains a small owner of configuration and lifecycle rather than a replacement API for FastAPI.

## References

- [FastAPI mounted applications](https://fastapi.tiangolo.com/advanced/sub-applications/)
- [FastAPI lifespan and mounted application behavior](https://fastapi.tiangolo.com/advanced/events/)
- [FastMCP FastAPI integration and lifespan requirements](https://gofastmcp.com/integrations/fastapi)
- [FastMCP OpenAPI integration](https://gofastmcp.com/integrations/openapi)

The codebase audit and isolated probes established the current behavior. This file specifies proposed changes; it does not indicate that the service or MCP integration has been implemented.
