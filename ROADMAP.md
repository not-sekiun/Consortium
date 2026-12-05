# Roadmap

This document tracks planned architectural improvements and longer-term capabilities for Consortium.

---

## Hot-Reloading & Hot-Unloading for HTTP-Owning Plugins

### Current State & Limitations

Plugins can contribute FastAPI routers (`app_service.include_router`) and ASGI mounts (`app_service.mount`) during startup. Once startup completes, `AppService.freeze()` attaches all registrations to the FastAPI application, enters mounted ASGI lifespans inside the server's single FastAPI `lifespan` `AsyncExitStack`, and locks further HTTP mutations (`AppConfigurationFrozenError`).

Because of this design, unloading or reloading any plugin that owns HTTP routes or mounts is currently blocked with `PluginRequiresServerRestartError`:

* **Frozen FastAPI routing:** Routes and mounts are added directly to the root `FastAPI` instance before `uvicorn` starts serving and cannot be removed or replaced mid-run.
* **Server-scoped ASGI lifespans:** Mounted ASGI app lifespans (for example, `consortium_mcp`'s `FastMCP` app) are tied to the server-wide `AsyncExitStack` and only exit on full server shutdown.
* **Zombie HTTP surfaces & leaked resources:** Allowing an unload without detaching HTTP registrations would either leave endpoints permanently returning `503 Service Unavailable` (with stale `/openapi.json` entries and leaked references) or route traffic into a torn-down plugin after `on_teardown()` has run.
* **No re-registration after unload:** Even if an HTTP plugin were unloaded, reloading it or reusing its URL prefix would fail against the frozen `AppService`.
* **Workaround today:** HTTP-owning plugins can still be stopped, started, cancelled, and restarted (`stop_plugin_by_plugin_id` / `start_plugin_by_plugin_id`). While stopped, `check_if_plugin_is_running` middleware returns `503 Service Unavailable` for their paths.

### Goal

Support live unloading, loading, and reloading of HTTP-owning plugins without restarting the Consortium server or dropping the listening socket.

### What It Will Take

1. **Swappable ASGI Routing Layer**
   * Serve a thin ASGI wrapper (or dynamic plugin dispatcher) behind `uvicorn` so plugin routers and mounts can be added, removed, or atomically swapped without mutating a frozen `FastAPI` instance in place.
2. **Per-Plugin Lifespan Management**
   * Give each mounted ASGI app its own `AsyncExitStack` managed by `AppService` (entered on plugin load, exited on plugin unload) instead of binding all mount lifespans to the server's root lifespan.
3. **In-Flight Request Draining**
   * Track active requests per plugin registration. On unload/reload, immediately reject new requests to that plugin's paths with `503`, wait for in-flight HTTP/SSE/WebSocket requests to drain (with a configurable timeout/force-cancel), and only then exit the plugin's lifespan and run `on_teardown()`.
4. **OpenAPI & Middleware Consistency**
   * Invalidate and rebuild the OpenAPI schema (`/openapi.json`, `/docs`) when plugin routes change, and ensure middleware lookups (`get_owner_for_path`, route-level auth policy resolution) read from a consistent snapshot during swaps.
5. **Cross-Plugin Schema Consumers**
   * Handle plugins that snapshot the parent app's OpenAPI schema at startup (such as `consortium_mcp`'s `FastMCP.from_fastapi(app=parent_app)`), either via a schema-change notification hook or coordinated re-sync/reload.
6. **Transactional Rollback on Reload Failure**
   * If a reloaded plugin fails `on_setup()`, route/namespace validation, or mount lifespan startup, roll back cleanly without leaving partial registrations or broken middleware state.


## Rename components to extensions coincides also with unifying component loading all at once

## Make Plugin database store available for all extensions
