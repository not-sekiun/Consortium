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

## Streaming Media Previews and Downloads in the Repository Web UI

### Current State & Limitations

The Repository Web UI authenticates every API call with a bearer token in the `Authorization` header. Requests the browser makes on its own (`<video>`/`<audio>`/`<img>` sources, PDF iframes, navigating to a download link) cannot carry that header, so the page fetches the whole file with `fetch()` into a `Blob` and plays or saves it from an object URL:

* **No progressive playback:** A large video downloads in full before playback starts and seeking is only possible after that.
* **Browser memory:** The whole file is held in memory for previews and for downloads (single files and batch ZIPs) before the save dialog appears.
* **Workaround today:** Image, PDF, audio and video previews over 50 MB ask before fetching, thumbnails are skipped above that size, and the Hex view reads any file in small pages.

The content endpoint already answers HTTP range requests (`206 Partial Content`), so the server side of streaming is in place; only authentication blocks it.

### Goal

Let the browser stream media and downloads directly from the content endpoint, with immediate playback, seeking and downloads written straight to disk.

### What It Will Take

1. **Browser-Native Authentication for Content Requests** (pick one)
   * **Short-lived signed URLs:** A route that issues a URL scoped to one resource (and subpath) and valid for about a minute. Smallest change; the URL can appear in logs and history while it is valid.
   * **Session cookie for the web UI:** An `HttpOnly`, `SameSite=Strict` cookie the plugin sets at login and checks alongside the bearer token, with CSRF protection for state-changing routes.
2. **Use Direct URLs in the UI**
   * Point media elements, PDF iframes, thumbnails and downloads at the authenticated URL instead of a `Blob`, then drop the 50 MB preview prompt.
3. **Revocation**
   * Signed URLs and cookies must stop working when the operator's session ends or their account is deleted or downgraded, consistent with the authorization model.
