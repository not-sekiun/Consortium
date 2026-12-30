# Middleware and Routing

Every HTTP request passes through server middleware before reaching FastAPI route
handlers. Several cross-cutting responses originate in these layers and are not listed on
individual routes in OpenAPI.

## Middleware pipeline

Middleware executes in the following order (outermost to innermost):

1. **Request logging (`RequestLogMiddleware`):** Logs HTTP requests and responses, and
   acts as a catch-all handler returning `500` (`INTERNAL_SERVER_ERROR`) if an unhandled
   exception escapes before response headers are sent.
2. **Remote host filtering (`RemoteHostMiddleware`):** Enforces `remote_host_whitelist`
   and `remote_host_blacklist` on client IPs. Blocked HTTP requests receive an empty
   `403`; blocked WebSocket handshakes close with code `1008`.
3. **Extension routing (`ExtensionDispatcher`):** Routes requests matching an
   extension-registered HTTP or WebSocket path directly to that extension's app, bypassing
   the remaining core middleware below.
4. **Authentication (`check_if_request_is_authenticated`):** Verifies the Bearer token on
   all routes except `POST /api/login` and `GET` requests to `/docs`, `/redoc`, and
   `/openapi.json` from the hosts that
   [`server.api_docs`](../../server-usage/server-configuration.md#api-docs) allows without
   a login. Unauthenticated requests receive an empty `401`. Authenticated requests for the
   docs from any other host receive a `404` (`NOT_FOUND_ERROR`), unless the setting is
   `authorized`.
5. **Request body size (`check_request_body_size`):** Enforces request body size caps and
   `Content-Length` requirements. See [Request and Rate Limits](limits.md).
6. **Shutdown gating (`check_if_server_is_shutting_down`):** Rejects new requests once
   graceful shutdown begins.

## Graceful shutdown responses

Once server shutdown starts, `check_if_server_is_shutting_down` rejects every new REST
request across all endpoints with `503 Service Unavailable` (`SERVICE_UNAVAILABLE_ERROR`),
including routes that do not declare `503` in OpenAPI.

## Extension-mounted HTTP routes

Extensions (such as plugins) can register custom HTTP routes, which are merged into
`/openapi.json`. Because `ExtensionDispatcher` intercepts these paths ahead of the core
REST middleware:

- **Host filtering and logging still apply:** `RemoteHostMiddleware` and request logging
  wrap extension routes.
- **Authentication is configured per extension:** Depending on how the extension
  registered its app, routes either require a valid Bearer token (returning an empty `401`
  when missing) or allow unauthenticated requests.
- **Availability gating:** Requests return `503` (`SERVICE_UNAVAILABLE_ERROR`) during
  server shutdown or whenever the owning runnable extension is not in the `RUNNING` state.
- **Core body-size middleware does not run:** Extension routes bypass the server's `1 MiB`
  request-body middleware and enforce their own limits if needed.
